# Runbook: from this repo to a submitted entry (follows AGENTS.md, steps 1-5)

Prerequisites on YOUR machine: Docker daemon (local), `uv`, `git`, Harbor
(`uv tool install harbor==0.20.0 --with websockets`), and a Google Cloud project
for the local Vertex AI model proxy (`kit/model_proxy/start.sh`).

## 1. Layout (already satisfied)
Repo root holds `submission.yaml`, `serve.py`, `harness.py`, `taskbridge.py` (unmodified official),
`requirements-ple.txt` (pinned), `ple_adapter/`, `engineering_agent/`. Keep this repo SEPARATE from the kit clone.

## 2. Dependencies
- Build-time (`install` in submission.yaml): `uv venv --python 3.12 /opt/harness/venv` + `requirements-ple.txt`
  (websockets 15.0.1, pypdf 6.17.0, openpyxl 3.1.5, python-docx 1.2.0).
- Optional (PyMuPDF, shapely, Pillow) are in `requirements.txt`; the harness imports them lazily. Add them to
  `requirements-ple.txt` (pinned with ==) only if you want drawing/CAD analysis inside the container.
- Local tests only: `requirements-dev.txt`.

## 3. Local pre-flight (no Docker)
    pip install -r requirements-ple.txt -r requirements-dev.txt
    python check_requirements.py
    python -m unittest tests.test_aec_plan tests.test_agents_md_rules tests.test_deadline_budget \
      tests.test_engineering_agent tests.test_incremental_equivalence tests.test_no_secrets \
      tests.test_ple_adapter tests.test_ple_official tests.test_zz_isolation

## 4. Official kit (needs Docker + model)
    git clone <competition repo> ple && cd ple
    export VERTEXAI_PROJECT=... MODEL_PROXY_URL=... MODEL_PROXY_KEY=...   # never commit these
    uv run python -m kit check ../visual-engineering-cad-agent --cancel-test
    uv run python eval/run.py ../visual-engineering-cad-agent      # writes artifacts/
    uv run python -m kit artifacts ../visual-engineering-cad-agent
    uv run python eval/run.py --artifacts ../visual-engineering-cad-agent

## 5. Commit harness + artifacts together, push, submit on Kaggle
    cd ../visual-engineering-cad-agent && git add -A && git commit -m "dev artifacts" && git push
Any harness change after this requires re-running the dev set and re-committing everything.
Repo history must stay <= 1 GiB; never edit artifacts/ by hand.
