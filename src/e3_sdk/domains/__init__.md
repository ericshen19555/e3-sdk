# `e3_sdk.domains`

Pure, strictly read-only domain APIs and parsers built on `e3_sdk.core`:

- `courses.py`: enrollment listing, NYCU/CCU shortname & term parsing, test-zone filtering, base64 SVG stripping, role shortnames.
- `materials.py`: course contents, folder intro/introfile backfill, subdirectory `filepath` preservation, extension-based typing, incremental updates, explicit `mod_supervideo` skip tracking.
- `assignments.py`: assignment rules, filetype group expansion, `00:00` due-time flagging, local late calculation, student submissions & feedback.
- `announcements.py`: news/Q&A/site news forums, `parentid` thread reconstruction, author prefix cleanup, internal E3 link detection.
- `grades.py`: overview grades and per-course grade items (auto-passing `userid`).
- `quizzes.py`: quiz metadata, attempts, review HTML parsing, question HTML cleanup, grading rules.
- `mail.py`: `local_dcpcmail` and `local_mail` read-only adapters (with explicit read-state caveat for `get_mail_message`).
- `teaching.py`: teacher/TA detection, roster merging with real student IDs, assignment grading bundles, UTF-8 BOM/Big5 CSV helpers.
- `timetable.py`: NYCU/CCU period tables, schedule parsers, public NYCU syllabus API.
- `notifications.py`: calendar action/upcoming events, popup notifications, reminder/activity planning.
