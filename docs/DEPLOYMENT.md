# Deployment guide: GitHub, then Render

This puts the app on a public URL using free services only:

* **GitHub** holds the code. Your key and your local database never go there.
* **Render** (free web service) builds the Docker image, which downloads the
  IPL data and builds the database itself, then runs the app.

Plan for about an hour the first time. All commands run in Git Bash in the
project folder with the virtual environment active.

---

## Part 1: before anything goes public

**1. Make sure your Gemini key cannot cost money.** A public demo shares one
key between every visitor. Open https://aistudio.google.com/, go to the API
keys page and check the project the key belongs to. If it says the project
uses the **free tier** (no billing account), the worst case is "quota
exhausted" until the daily reset, never a bill. If billing is enabled, create
a new key in a project without billing and use that one for the demo.

**2. Make sure everything passes locally.**

```bash
python -m ruff check . && python -m pytest
```

Expected: `All checks passed!` and every test passing.

---

## Part 2: push to GitHub

**1. Tell git who you are** (once per computer):

```bash
git config --global user.name "Niladri Deb"
git config --global user.email "you@example.com"   # the email on your GitHub account
```

**2. Turn the folder into a git repository:**

```bash
git init -b main
git add .
```

**3. Check what is about to be committed. Do not skip this step.**

```bash
git status --short | grep -E "\.env$|\.duckdb|\.sqlite|data/raw" || echo "OK: no secrets or data staged"
git check-ignore -v .env
```

Expected:

* `OK: no secrets or data staged`
* a line ending in `.env`, which shows the file is ignored.

If the first command lists anything, stop: run `git reset`, check
`.gitignore`, and ask for help before continuing.

**4. Commit:**

```bash
git commit -m "Cricket AI by Niladri Deb: stats assistant and clip copy drafter"
```

**5. Create an empty repository on GitHub.** On github.com, click **New
repository**. Name it `niladri-cricket-ai`, set it to Public, and leave every
"initialize" box **unticked** (no README, .gitignore or licence; the project
already has them).

**6. Push:**

```bash
git remote add origin https://github.com/Nilud7/niladri-cricket-ai.git
git push -u origin main
```

A browser window may open to sign in to GitHub; that is Git Credential
Manager, which comes with Git for Windows. When it finishes, refresh the
GitHub page: you should see the code and the README.

**7. Check on GitHub** that there is no `.env` file and no `data/cricket.duckdb`
in the file list. Only `data/seed/` should be under `data/`.

---

## Part 3: deploy on Render

**1. Sign up** at https://render.com with your GitHub account. No card is
needed for the free plan.

**2. Create the service from the Blueprint.** In the Render dashboard choose
**New → Blueprint**, connect the `niladri-cricket-ai` repository and select it. Render
reads `render.yaml` and shows one web service called `niladri-cricket-ai` on the
**Free** plan in **Oregon**.

* Check it says **Free**. `render.yaml` sets `plan: free`; without it Render
  would pick a paid instance.

**3. Enter the key.** Render asks for `GEMINI_API_KEY` because it is marked
`sync: false`. Paste the key there, and only there. Render asks for it only
when the Blueprint is first created; to change it later, use the service's
**Environment** tab.

**4. Deploy** with **Apply**. Open the service's **Logs**. The first build
takes several minutes and you should see, in order:

1. `pip install` of the requirements
2. `Downloading https://cricsheet.org/downloads/ipl_json.zip`
3. `processed 200/... files` up to `loaded this run`
4. the data-quality report ending in `Result: OK`
5. `Wrote .../value_catalog.md`
6. `Listening at: http://0.0.0.0:10000` (or another port Render chose)
7. the health check passing and the service marked **Live**

**5. Try it.** Open the URL Render shows, for example
`https://niladri-cricket-ai.onrender.com` (Render adds a few characters if the name is taken):

* `/healthz` should show `"status":"ok"`, `"db_ok":true`,
  `"provider":"gemini"`, `"key_configured":true`.
* On the Stats page, ask "Who scored the most runs in IPL 2025?".

---

## What to expect from the free plan

| Behaviour | Why | What to do |
|---|---|---|
| The first page after a quiet spell takes about a minute | Free services sleep after 15 minutes without traffic | Say so in the README; open the link a minute before a demo |
| Clip reviews disappear after a restart | Free services have no persistent disk | Fine for a demo. The cricket data is rebuilt on every deploy |
| Answers slower than on your laptop | 0.1 CPU | Expected. Model time still dominates |
| "Too many requests" | `RATE_LIMIT=10/minute` per visitor | Raise it in the Environment tab if needed |
| "The language model is not responding" | Gemini free tier busy or daily quota used up | Wait, or switch `GEMINI_MODEL` in the Environment tab |

## Updating

Every `git push` to `main` redeploys automatically (`autoDeployTrigger:
commit`), including a fresh download of the IPL data.

## Troubleshooting

| In the build log | Cause | Fix |
|---|---|---|
| Fails at `Downloading ... cricsheet.org` | Cricsheet unreachable during the build | Retry with **Manual Deploy → Deploy latest commit** |
| `FAIL` in the data-quality report, then the build stops | The new Cricsheet data broke a check (by design, a bad database never ships) | Read the failing check, reproduce locally with `python -m scripts.build_db --force` and `python -m scripts.qa_db` |
| Service restarts with "out of memory" | 512 MB exceeded | Lower `DB_MEMORY_LIMIT_MB` to 100 in the Environment tab |
| Health check failing, `db_ok: false` | Database missing from the image | Check the build log for the `build_db` step |
| `key_configured: false` | Key not set | Add `GEMINI_API_KEY` in the Environment tab, then redeploy |
| Port errors | The app ignored `$PORT` | The Dockerfile `CMD` must use `${PORT:-7860}`; a test checks this |
| Gemini says 'User location is not supported for the API use' | Google blocks some cloud server addresses, including Render's Singapore region | Use Oregon. Render can't change a service's region, so delete the service and let the Blueprint recreate it |

## If you outgrow the free plan

* **Google Cloud Run** runs the same image with more memory and faster cold
  starts. It needs a billing account but has a monthly free allowance.
* **Render's paid plans** remove the sleep.
