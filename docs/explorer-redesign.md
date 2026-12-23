# Career Explorer redesign

Use branch `codex/explorer-redesign`. The recovery checkpoint is `b8ee1f1`. Check the branch, HEAD, working tree and preview URL before each annotation round. Compare the rendered journey against this register before replacing either template. Record changes here and checkpoint the code together. Keep local documents, review files and databases out of Git. Production deployment is a separate decision.

## Feature register and regression checklist

| Screen | Check before handover |
| --- | --- |
| Start | One heading “Select a role as your starting point”. Search by title or use an example. No stale comparison or shortlist controls on a fresh start. |
| Grade choice | After search or an example, show the selected role and grade. Count ranked links for Same grade, Higher grade and Both. Default to Both, disable empty choices and offer Change. Student Administration Officer currently has 23 + 16 = 39. Switch grades from the header and check suggestions, map and All roles highlights. Preserve the shortlist. Lower grades are a separate map opt-in. |
| Finding linked roles | Start only after Find linked roles. Spinner and one message for five seconds. No navigation arrows or checklist. |
| Guided options | Preserve the 11 December walkthrough. Explain the link and grade relative to the named starting role. Offer another suggestion and a way to learn more. Check long titles, missing activities and exhausted suggestions. Avoid repeats per starting role in the tab until reset. |
| Comparison | Distinguish starting and explored roles. Check shared work and differences. Change the starting role from comparison and verify the new walkthrough. Check the original role description and Word download. |
| Map and All roles | Check grade filters, keyboard access to highlighted roles, focus on opening and closing, selection and explicit inspection. Back should identify the correct destination. |
| Shortlist | Add or keep exploring. Check three roles, fourth-role replacement, cancellation, removal and undo. Return to options, map or All roles according to entry point. |
| Development | Select a capability and build a draft. Inspect six cards and the next six. Check action, evidence and behavioural indicator. Preserve selections on return. |
| Draft plan | Check selected activities, example notice, copy for PDRP and print layout. Return to choices and shortlist. Start over to clear test selections. |

## Local preview

Run from the parent project directory containing this worktree and local data. Use the project virtual environment with python-docx installed. The preview reads SQLite and the saved mapping snapshot at startup. Restart for data changes and refresh for template changes.

```powershell
$root=$PWD.Path
Set-Location output/explorer-copy
$env:PYTHONPATH="$PWD\src"
$env:PYTHONDONTWRITEBYTECODE='1'
& "$root\.venv\Scripts\python.exe" -m pd_extractor.explorer_preview --database "$root/data/generated/pd_management_unified.sqlite3" --reviews "$root/work/refreshed-22dec/saved-mappings-full.json" --documents "$HOME/OneDrive/PDs/PD_Update/All_DOCX" --port 8769
```

Open [the local Explorer](http://127.0.0.1:8769/career-explorer). In another PowerShell window from the parent project run

```powershell
& .\.venv\Scripts\python.exe output/explorer-copy/scripts/check_explorer_preview.py
```

## Verification scope

The December snapshot has 1,039 roles with document links and 121 reviewed roles. Only compatible published reviews support direct reviewed comparisons. Check Payroll Officer against Payroll Disbursement Officer for 11 shared activities. Missing data must not imply zero overlap.

The HTTP check verifies document availability flags, three sample journeys and downloads, all 20 capabilities at Adept, and unavailable routes. Browser checks covered Student Administration Officer through draft and copy, returning to choices and shortlist, changing to Payroll Officer, and keyboard access to highlighted roles. Actual print output and live generation remain unverified.

The loopback preview uses the existing ranking function. It pairs twelve common example activities with real indicators for the chosen capability and level. These activities are illustrative and do not use a live provider or personalise actions to the role. The preview adds no production routes.
