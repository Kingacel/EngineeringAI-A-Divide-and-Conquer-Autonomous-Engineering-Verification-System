# Running EngineeringAI in the Cloud (Zero Heavy Work on Your Laptop)

Your laptop only acts as a thin terminal/browser. All Docker builds, `kit check`, unit tests, and the 29-task `eval/run.py` evaluation run on cloud compute.

> **Important PLE rule:** The competition kit (`google-research/ple`) must live **beside** this repository (`../ple`), never inside it, and runtime model calls must go through the official Vertex AI proxy (`MODEL_PROXY_URL` / `MODEL_PROXY_KEY`).

---

## Option A: GitHub Codespaces (Easiest — runs in your browser)

1. Push this repository to GitHub (the **inner** folder containing `submission.yaml`, `serve.py`, `.devcontainer/`, etc.).
2. On GitHub, click **Code -> Codespaces -> Create codespace on main** (choose **8 cores / 16 GB RAM** or higher so Docker + PLE fit comfortably).
3. `.devcontainer/devcontainer.json` automatically provisions Python 3.12, Docker-in-Docker, `gh`, `gcloud`, and runs `.devcontainer/setup.sh` (`uv`, `harbor==0.20.0`, `.venv-cloud`, and clones `../ple`).
4. Inside the Codespace terminal:
   ```bash
   gcloud auth application-default login
   export VERTEXAI_PROJECT="<your-gcp-project-id>"
   export HF_TOKEN="<your-huggingface-read-token>"

   bash scripts/cloud/run_cloud_ple.sh tests
   bash scripts/cloud/run_cloud_ple.sh proxy
   bash scripts/cloud/run_cloud_ple.sh check
   bash scripts/cloud/run_cloud_ple.sh eval-bg
   ```
   With `eval-bg`, you can close your laptop and check progress later with:
   ```bash
   bash scripts/cloud/run_cloud_ple.sh status
   ```

---

## Option B: Google Cloud Compute Engine VM (via Google Cloud Shell)

You do **not** need `gcloud` or `docker` installed on your laptop. Open **Google Cloud Shell** in your browser and create an 8-vCPU VM:

```bash
gcloud compute instances create ple-runner \
  --zone=us-central1-a \
  --machine-type=e2-standard-8 \
  --boot-disk-size=100GB \
  --image-family=ubuntu-2404-lts-amd64 \
  --image-project=ubuntu-os-cloud \
  --scopes=cloud-platform
```

SSH into the VM from Cloud Shell (`gcloud compute ssh ple-runner --zone=us-central1-a`), clone your repo, and run:

```bash
bash scripts/cloud/gce_bootstrap.sh
newgrp docker

export VERTEXAI_PROJECT="<your-gcp-project-id>"
export HF_TOKEN="<your-huggingface-read-token>"

bash scripts/cloud/run_cloud_ple.sh tests
bash scripts/cloud/run_cloud_ple.sh proxy
bash scripts/cloud/run_cloud_ple.sh check
bash scripts/cloud/run_cloud_ple.sh eval-bg
```

When `eval` finishes, validate and commit `artifacts/` from the cloud machine:

```bash
bash scripts/cloud/run_cloud_ple.sh artifacts
git add -A && git commit -m "dev artifacts" && git push
```

Stop/delete the VM when done (`gcloud compute instances delete ple-runner --zone=us-central1-a`) to avoid idle charges.

---

## Option C: Unattended GitHub Actions

Once pushed to GitHub, `.github/workflows/ple-full.yml` can run the entire `prep` -> `dev` (29 tasks) -> `finalize` pipeline automatically on GitHub's cloud runners when you add the repository secrets `GCP_SA_KEY`, `VERTEXAI_PROJECT`, and `HF_TOKEN`.
