# Threads Round 3 UI acceptance

Playwright opened the local App_Video UI at 127.0.0.1:5078 against a
SQLite backup of the existing Market Intelligence database. Background
workers were disabled; no data was sent to Gemini.

- The source export threads_trend_20261129_1548.json has 100 unique posts.
  All 100 post IDs appeared as visible links in the run's "Bài mới đạt
  chuẩn" table. The table showed 101 rows with viral analysis because one
  additional qualifying post was present in that run view.
- The @iubezl row displayed source content, viral reason, hook, content
  structure, affiliate opportunity, and commercial assessment.
- Raw displayed the original topic, analysis, traffic_analysis and
  commercial_assessment fields. Nạp Studio showed them for manual editing.
- The matching 100 database items and API detail responses contained all
  four fields. Legacy-format mapping and preservation of manually edited
  content/metadata are covered by targeted tests.

Evidence: threads_run_100.png, threads_raw_iubezl.png, and
threads_studio_iubezl.png in this folder.
