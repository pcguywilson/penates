#!/usr/bin/env python3
"""Offline tests for LinkedIn external-apply classifier (no network)."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import discover

HERE = os.path.dirname(os.path.abspath(__file__))
FIX = os.path.join(HERE, "fixtures")
fails = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  <-- " + str(detail)))
    if not cond:
        fails.append(name)


yes = open(os.path.join(FIX, "li_offsite_yes.html"), encoding="utf-8").read()
no = open(os.path.join(FIX, "li_offsite_no.html"), encoding="utf-8").read()

check("offsite icon => external", discover.linkedin_is_external_apply(yes) is True)
check("plain Apply => Easy Apply", discover.linkedin_is_external_apply(no) is False)
check("empty html => not external", discover.linkedin_is_external_apply("") is False)
check("None html => not external", discover.linkedin_is_external_apply(None) is False)

check("view url strips query",
      discover.linkedin_view_url(
          "https://www.linkedin.com/jobs/view/senior-devops-at-acme-4465248321?trk=public")
      == "https://www.linkedin.com/jobs/view/4465248321")
check("view url numeric path",
      discover.linkedin_view_url("https://www.linkedin.com/jobs/view/4496476829")
      == "https://www.linkedin.com/jobs/view/4496476829")
check("view url missing id", discover.linkedin_view_url("https://www.linkedin.com/jobs/") == "")

desc = discover.linkedin_page_description(yes)
check("page desc strips tags", "Senior DevOps" in desc and "<b>" not in desc, desc)
check("easy-apply page still has desc",
      "Easy Apply only" in discover.linkedin_page_description(no))

print("\n" + ("ALL PASS" if not fails else "FAILURES: " + ", ".join(fails)))
sys.exit(1 if fails else 0)
