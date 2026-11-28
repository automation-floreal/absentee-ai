# Setup guide — Absentee AI on GitHub (free)

Takes about 20 minutes. You need a free GitHub account and Google Chrome or Edge.

---

## Step 1 — Create the repository

1. Sign in at <https://github.com>.
2. Top right **+** → **New repository**.
3. Repository name: `absentee-ai`. Choose **Public** (GitHub Pages is free only for public repositories; the test data uses fake names).
4. Do **not** tick "Add a README". Click **Create repository**.

## Step 2 — Upload the files

Unzip `absentee-ai.zip`. You get a folder `absentee-ai/` plus a test file `test-upload_next-7-days.csv` (keep that for step 8).

**Option A — GitHub Desktop (easiest, recommended)**
1. Install GitHub Desktop from <https://desktop.github.com> and sign in.
2. File → **Clone repository** → pick `absentee-ai` → choose a folder.
3. Copy **everything inside** the unzipped `absentee-ai/` folder into the cloned folder (including the hidden `.github` folder — on Windows enable *View → Hidden items*; on Mac press `Cmd+Shift+.` in Finder).
4. In GitHub Desktop write a summary "First version" → **Commit to main** → **Push origin**.

**Option B — in the browser**
1. On the empty repository page click **uploading an existing file**.
2. Drag in all files and folders from inside `absentee-ai/`. Click **Commit changes**.
3. Hidden folders are often skipped by drag-and-drop. Check that `.github/workflows/pipeline.yml` exists in the repo. If not: **Add file → Create new file**, type the name `.github/workflows/pipeline.yml`, paste the contents of that file from the zip, and commit.

## Step 3 — Allow the workflow to save results

Repository **Settings** → **Actions** → **General** → *Workflow permissions* → select **Read and write permissions** → **Save**.

## Step 4 — Turn on GitHub Pages

**Settings** → **Pages** → *Build and deployment* → Source: **GitHub Actions**. (No branch or folder to pick; the workflow publishes the `docs/` folder itself.)

## Step 5 — First run

1. Open the **Actions** tab. If asked, click **I understand my workflows, go ahead and enable them**.
2. Click **Retrain and publish** on the left → **Run workflow** → **Run workflow**.
3. Wait 3–6 minutes until both jobs (*retrain*, *deploy*) are green ✓.
4. Your app is at **`https://<your-username>.github.io/absentee-ai/`** (also shown under Settings → Pages). Open it on your PC and phone.

The test data ends 7 working days before the first run, so the app shows a yellow note *"latest punch data is from … (N days ago)"*. That is expected; step 8 fills the gap.

## Step 6 — Create the access token (for the Import screen)

1. GitHub → your picture (top right) → **Settings** → **Developer settings** → **Personal access tokens** → **Fine-grained tokens** → **Generate new token**.
2. Token name: `absentee-ai import`. Expiration: e.g. 90 days (set a reminder to renew).
3. Repository access: **Only select repositories** → `absentee-ai`.
4. Permissions → Repository permissions:
   - **Contents: Read and write**
   - **Actions: Read-only**
   - (Metadata: Read-only is added automatically)
5. **Generate token** and copy it (starts with `github_pat_`). You will not see it again.

## Step 7 — Connect the app

1. Open the app → **Import data**.
2. Owner and Repository are filled in automatically from the web address (check them). Branch: `main`. Paste the token.
3. Click **Save**, then **Test connection**. You should see *Connected to …/absentee-ai · workflow found*.

The token is stored only in this browser. On a shared PC, click **Clear token** when finished.

## Step 8 — First import (end-to-end test)

1. Import screen → *What are you uploading?* **Punch log** → choose `test-upload_next-7-days.csv` from the zip.
2. Check the summary: about 10,500 rows, 0 errors, dates 19 Nov → 27 Nov 2026, preview looks right.
3. Click **Upload and retrain**. The status changes to **Retraining…** and checks every 15 seconds.
4. After 3–6 minutes it says **✓ Done** and the header shows *Data up to: 26 Nov 2026*. The import log shows *accepted, +10,526 rows*.
5. **Dedupe test:** upload the same file again → the log shows *+0 rows, 10,526 duplicates*.
6. **Rejection test:** upload any CSV without an employee ID or date column → the app stops you; a file that reaches GitHub with bad columns is listed as *rejected* with the reason.

If you have Python installed you can make more test files later:
`python scripts/generate_test_data.py --next 7` (the next 7 working days after the current history, up to yesterday).

## Everyday use

- **Daily import:** export punches from the biometric software (CSV or Excel) → Import screen → upload. Overlapping days are fine.
- **Nightly:** the workflow runs at 00:00 Dhaka time by itself. GitHub may delay scheduled runs by up to an hour and pauses them in repositories with no activity for 60 days; uploading data or a manual run keeps it active.
- **Manual retrain:** Actions → *Retrain and publish* → *Run workflow*.
- **Settings:** edit `config.yaml` on GitHub (pencil icon) — shifts, late threshold, payday day, OT coverage factor, required headcount per line. Saving starts a retrain.
- **Print / PDF:** Overview → *Print / Save as PDF*.

## Troubleshooting

| Problem | Fix |
|---|---|
| Run fails at "Commit results" with a 403 | Step 3: set *Read and write permissions*. |
| Run fails at "deploy" / Pages 404 | Step 4: Pages source must be *GitHub Actions*; re-run the workflow. |
| Test connection: *401 Bad credentials* | Token copied wrongly or expired — make a new one (step 6). |
| Upload: *403 / Resource not accessible* | Token needs **Contents: Read and write** on this repository. |
| Status stays "waiting for GitHub to start" | Check the Actions tab; workflows may still be disabled (step 5.1). |
| App shows old numbers after "Done" | Refresh the page once (browser cache). |
| A file is rejected | Open Import data → Import log: the reason is shown (e.g. missing column, more than 20% bad dates). Fix the mapping or date format and upload again. |
