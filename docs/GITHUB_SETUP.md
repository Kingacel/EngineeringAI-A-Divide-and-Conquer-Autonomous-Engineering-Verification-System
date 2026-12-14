# Put the project on GitHub and run the checks

I could not do this for you (no network or GitHub login in my environment). Do these steps on your machine.

## 1. Create the repository and push
1. On GitHub create an EMPTY repository (no README/licence), e.g. `EngineeringAI`. Public or private is your choice; the competition also needs it public at the end.
2. In the unzipped project folder:
```bash
git init -b main
git add -A
git commit -m "EngineeringAI PLE harness"
git remote add origin https://github.com/<your-user>/<your-repo>.git
git push -u origin main
```
The project is its OWN repository root (the files `submission.yaml`, `serve.py`, `taskbridge.py`, `requirements-ple.txt` sit at the top level), as the kit requires.
Before pushing, run `python -m unittest tests.test_no_secrets` once more - it scans for keys, personal paths and image metadata. `.gitignore` already excludes `.env*`, keys and caches.

## 2. What runs automatically (`.github/workflows/ci.yml`)
Open the repository's **Actions** tab after the push.
| Job | Runs | Meaning |
|---|---|---|
| `tests` | on every push / pull request | the 140 project tests with the REAL `websockets` package, plus `check_requirements.py` |
| `original-core` | on every push (informational, may fail) | the four original CAD-core tests; they need PyMuPDF/shapely, so this shows whether they pass on a normal machine |
| `official-kit` | **manual only**: Actions -> ci -> *Run workflow* -> tick *run_kit_check* | the competition's `kit check` (submission.yaml, files, build, model, listen, smoke, cancel) |

## 3. Secrets for the manual kit job
The kit's `model`, `smoke` and `cancel` stages need a model. For `google-cloud/` models the kit documentation says to run its local Vertex AI proxy in YOUR Google Cloud project.
Add repository secrets (Settings -> Secrets and variables -> Actions): `VERTEXAI_PROJECT`, `MODEL_PROXY_URL`, `MODEL_PROXY_KEY`. Without them the first stages still run and the job then fails at `model` - the uploaded logs (`plebench-logs`) show which stages passed.
Never put keys in any file in the repository.

## 4. Not covered by CI
The 29-task dev-set run (`eval/run.py`, needs Harbor, Docker and a judge) and the generation of `artifacts/`. Do that locally as described in the kit, then `git add -A && git commit` and push again - artifacts must be created by the kit, never by hand.
