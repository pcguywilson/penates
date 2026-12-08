#!/usr/bin/env python3
"""Discover new jobs and add them to the local store (data/jobs.json).

Local + free. Uses JobSpy (MIT) to search LinkedIn, Indeed, ZipRecruiter and Google Jobs for
your search terms (config.json "terms", or --terms), keeps remote US postings, and writes
the NEW ones (deduped by URL against everything already in the store) as status
'discovered'. Run it as a batch; then `python report.py` or GET /stats show the pipeline.

  pip install python-jobspy          # one-time
  python discover.py                 # your configured terms, last 7 days
  python discover.py --terms "registered nurse,charge nurse" --results 30 --hours 72
"""
import argparse, sys, math, re, time, random
import jobs_store, titles

DESC_CAP = 20000
LI_OFFSITE_MARK = "apply-button__offsite-apply-icon-svg"
LI_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
         "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
_LI_ID_RE = re.compile(r"/jobs/view/(?:[^/?#]*-)?(\d+)", re.I)
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def _clean(x):
    if x is None: return ""
    if isinstance(x, float) and math.isnan(x): return ""
    v = str(x).strip()
    return "" if v.lower() == "nan" else v


def _salary(r):
    def k(x):
        try: x = float(x)
        except Exception: return None
        if math.isnan(x) or x <= 0: return None   # pandas NaN -> no "$nan" salaries
        return ("$%.0fk" % (x / 1000)) if x >= 1000 else ("$%.0f" % x)
    lo, hi = k(r.get("min_amount")), k(r.get("max_amount"))
    if not lo and not hi: return ""
    rng = (lo + "-" + hi) if lo and hi else (lo or hi)
    iv = str(r.get("interval") or "").lower()
    return rng + ("/yr" if "year" in iv else "/hr" if "hour" in iv else "")


def linkedin_is_external_apply(html):
    """True when the public LinkedIn job page shows an offsite/external Apply button."""
    return bool(html) and LI_OFFSITE_MARK in html


def _strip_html(html):
    if not html:
        return ""
    t = _TAG_RE.sub(" ", html)
    return _WS_RE.sub(" ", t).strip()


def linkedin_page_description(html):
    """Plain-text description from a LinkedIn public job page, or ''."""
    if not html:
        return ""
    m = re.search(
        r'class="[^"]*show-more-less-html__markup[^"]*"[^>]*>(.*?)</div>',
        html, re.I | re.S)
    if not m:
        m = re.search(
            r'class="[^"]*description__text[^"]*"[^>]*>(.*?)</div>',
            html, re.I | re.S)
    return _strip_html(m.group(1) if m else "")[:DESC_CAP]


def linkedin_view_url(job_url):
    """Canonical /jobs/view/<id> URL (query stripped), or '' if no id."""
    u = (job_url or "").split("#")[0].split("?")[0]
    m = _LI_ID_RE.search(u)
    if not m:
        return ""
    return "https://www.linkedin.com/jobs/view/" + m.group(1)


def _store_urls():
    """Normalized URLs already in the store (skip page-check for these)."""
    q = jobs_store.load().get("queue") or []
    return {jobs_store._norm_url(r.get("url")) for r in q if r.get("url")}


def _check_linkedin_pages(pending, li_checks):
    """Fetch LinkedIn pages for rows lacking job_url_direct.

    Returns (kept_rows, checked, external_kept, easy_skipped, budget_skipped, waited_s).
    Sleeps 30s before the first check. On HTTP 429/999, backs off instead of
    stopping: 60s then retry the same URL, 120s on the second 429/999, and the
    third 429/999 stops checks for the run. Those waits (plus the cooldown) are
    returned as waited_s. Still stops on 2 consecutive other errors. Spacing
    between checks stays 1.5-3s. Over-budget rows are dropped this run.
    """
    kept, checked, external, easy, skipped = [], 0, 0, 0, 0
    waited = 0
    if li_checks <= 0:
        return kept, 0, 0, 0, len(pending), waited

    try:
        import requests
    except Exception:
        print("  [linkedin] requests missing; dropping %d queued checks" % len(pending))
        return kept, 0, 0, 0, len(pending), waited

    consecutive_err = 0
    rate_limits = 0
    stop = False
    for i, item in enumerate(pending):
        if stop or checked >= li_checks:
            skipped += len(pending) - i
            break
        view = linkedin_view_url(item["li_url"])
        if not view:
            easy += 1
            continue
        if checked == 0:
            print("  [linkedin] cooldown 30s before page checks")
            time.sleep(30)
            waited += 30
        else:
            time.sleep(random.uniform(1.5, 3.0))
        checked += 1
        html = None
        while True:
            try:
                resp = requests.get(view, headers={"User-Agent": LI_UA}, timeout=20)
                code = resp.status_code
            except Exception as e:
                consecutive_err += 1
                print("  [linkedin] fetch error: %s" % str(e)[:80])
                if consecutive_err >= 2:
                    print("  [linkedin] 2 consecutive errors - stopping page checks")
                    skipped += len(pending) - i - 1
                    stop = True
                break
            if code in (429, 999):
                rate_limits += 1
                if rate_limits >= 3:
                    print("  [linkedin] HTTP %d - stopping page checks for this run" % code)
                    skipped += 1 + (len(pending) - i - 1)
                    stop = True
                    break
                delay = 60 if rate_limits == 1 else 120
                print("  [linkedin] HTTP %d - backing off %ds, retrying %s" % (code, delay, view))
                time.sleep(delay)
                waited += delay
                continue
            if code >= 400:
                consecutive_err += 1
                print("  [linkedin] HTTP %d on %s" % (code, view))
                if consecutive_err >= 2:
                    print("  [linkedin] 2 consecutive errors - stopping page checks")
                    skipped += len(pending) - i - 1
                    stop = True
                break
            consecutive_err = 0
            html = resp.text or ""
            break
        if stop:
            break
        if html is None:
            continue

        if not linkedin_is_external_apply(html):
            easy += 1
            continue
        row = item["row"]
        if not row.get("desc"):
            page_desc = linkedin_page_description(html)
            if page_desc:
                row["desc"] = page_desc[:DESC_CAP]
                if len(page_desc) > DESC_CAP:
                    row["desc_truncated"] = True
        kept.append(row)
        external += 1

    return kept, checked, external, easy, skipped, waited


DEFAULT_TERMS = [
    "devops engineer", "site reliability engineer", "cloud engineer",
    "platform engineer", "infrastructure engineer",
    "systems administrator", "systems engineer", "systems analyst",
]
def discover(terms, results, hours, sites, include_easy=False, li_checks=60):
    try:
        from jobspy import scrape_jobs
    except Exception:
        sys.exit("Missing JobSpy. Install it first:  pip install python-jobspy")

    import serve as _serve
    batch, seen = [], set()
    li_pending = []
    have = _store_urls()
    for term in terms:
        try:
            df = scrape_jobs(site_name=sites, search_term=term, google_search_term=term + " remote",
                             location="United States", results_wanted=results, hours_old=hours,
                             country_indeed="USA", is_remote=True)
        except Exception as e:
            print("  [%-30s] scrape failed: %s" % (term, str(e)[:60])); continue
        n_kept = 0
        for _, r in df.iterrows():
            site = str(r.get("site") or "")
            direct = _clean(r.get("job_url_direct"))
            job_url = _clean(r.get("job_url"))
            title = _clean(r.get("title"))
            # LinkedIn without a direct apply URL: keep the LinkedIn job_url and
            # decide Easy Apply vs external via a page check (after title/remote gates).
            need_li_check = (site == "linkedin" and not direct and not include_easy)
            url = direct or job_url
            if need_li_check:
                url = job_url
            if not url or url in seen:
                continue
            seen.add(url)
            if not titles.keep(title):
                continue
            loc = _clean(r.get("location"))
            # JobSpy is_remote is often true for onsite/hybrid titles; drop those
            # at ingest (same gate as serve._passes_remote_only).
            if _serve._explicit_onsite_hybrid_blocks_remote({"role": title, "location": loc}):
                continue
            if need_li_check:
                if jobs_store._norm_url(url) in have:
                    continue   # already in store — no page fetch
                desc = _clean(r.get("description"))
                row = {"url": url, "company": _clean(r.get("company")),
                       "role": title[:120], "source": "jobspy:linkedin",
                       "posted": _clean(r.get("date_posted")),
                       "location": loc,
                       "workplace": "",
                       "salary": _salary(r),
                       "desc": desc[:DESC_CAP]}
                jt = _serve._stored_job_type(r.get("job_type"))
                if jt:
                    row["job_type"] = jt
                if r.get("is_remote"):
                    row["remote_hint"] = True
                if len(desc) > DESC_CAP:
                    row["desc_truncated"] = True
                li_pending.append({"li_url": url, "row": row})
                continue
            desc = _clean(r.get("description"))
            # is_remote is a hint only — never stamp workplace=Remote from it.
            # job_type is stored when JobSpy has one (fulltime/contract/parttime).
            # internship maps to part_time. Read-time classification still runs.
            row = {"url": url, "company": _clean(r.get("company")),
                   "role": title[:120], "source": "jobspy:" + site,
                   "posted": _clean(r.get("date_posted")),
                   "location": loc,
                   "workplace": "",
                   "salary": _salary(r),
                   "desc": desc[:DESC_CAP]}
            jt = _serve._stored_job_type(r.get("job_type"))
            if jt:
                row["job_type"] = jt
            if r.get("is_remote"):
                row["remote_hint"] = True
            if len(desc) > DESC_CAP:
                row["desc_truncated"] = True
            batch.append(row)
            n_kept += 1
        print("  %-32s %d in-lane" % (term, n_kept))

    li_kept, li_checked, li_ext, li_easy, li_skip, li_waited = _check_linkedin_pages(
        li_pending, li_checks)
    batch.extend(li_kept)
    print("LinkedIn: %d checked, %d external kept, %d Easy Apply skipped, "
          "%d skipped (budget/429), waited %ds"
          % (li_checked, li_ext, li_easy, li_skip, li_waited))

    added = jobs_store.add_discovered(batch)
    # Mark aggregator rows that lack positive remote confirmation as filtered.
    # Re-run remote_unconfirmed / remote_unknown; restore when they now pass.
    # Never touches user statuses.
    filtered, restored = jobs_store.reconcile_remote_only()
    print("\n%d in-lane postings found, %d NEW added to the store "
          "(the rest were already there)." % (len(batch), added))
    if filtered:
        print("%d discovered jobspy/builtin rows marked filtered "
              "(remote_unknown / not_remote)." % filtered)
    if restored:
        print("%d remote_unknown/unconfirmed rows restored to discovered." % restored)
    if added:
        print("They're status 'discovered' -- triage with `python report.py` "
              "or GET http://127.0.0.1:8765/jobs?status=discovered")
    return added


def main():
    ap = argparse.ArgumentParser(description="Add newly-discovered jobs to the local store")
    ap.add_argument("--terms", default="", help="comma-separated search terms (default: config.json terms)")
    ap.add_argument("--results", type=int, default=25, help="results wanted per term per site")
    ap.add_argument("--hours", type=int, default=168, help="max posting age in hours (default 7 days)")
    ap.add_argument("--sites", default="linkedin,indeed,google",
                    help="comma-separated: linkedin,indeed,zip_recruiter,glassdoor,google")
    ap.add_argument("--include-easy-apply", action="store_true",
                    help="keep LinkedIn Easy Apply jobs too (default: skip them)")
    ap.add_argument("--li-checks", type=int, default=60,
                    help="max LinkedIn page checks per run to classify external vs Easy Apply (0 disables)")
    a = ap.parse_args()
    terms = [t.strip() for t in a.terms.split(",") if t.strip()] or jobs_store.config_terms(DEFAULT_TERMS)
    sites = [s.strip() for s in a.sites.split(",") if s.strip()]
    print("Discovering (remote, US) across %s\nTerms: %s\n" % (", ".join(sites), ", ".join(terms)))
    discover(terms, a.results, a.hours, sites, a.include_easy_apply, a.li_checks)


if __name__ == "__main__":
    main()
