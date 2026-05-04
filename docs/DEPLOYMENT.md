# Deploying the GitHub Code Assistant

A practical guide covering every deployment target — from a developer laptop through to a production cloud environment. Each tier builds on the previous one.

---

## Architecture Overview

The system has four runtime dependencies that must be co-deployed:

| Component | Technology | Stateful? |
|---|---|---|
| API server | FastAPI + uvicorn | No (reads from disk on startup) |
| Vector indexes | FAISS files on disk (`data/indexes/`) | Yes — must persist across restarts |
| Chat history | Redis | Yes — must persist across restarts |
| LLM inference | Groq Cloud (external API) | No |

The embedding model (`all-MiniLM-L6-v2`, ~22 MB) is downloaded once to `~/.cache/huggingface/` and cached — no network required after the first run.

---

## Tier 0 — Local Development (current setup)

**Use when:** Running on a single developer machine.

### Steps

```bash
# 1. Start Redis via Docker
docker run -d -p 6379:6379 --name redis redis:7

# 2. Activate virtualenv and install dependencies
python -m pip install -r requirements.txt

# 3. Copy and fill .env
cp .env.example .env
# Set: GROQ_API_TOKEN, ADMIN_TOKEN

# 4. Start the API server with hot-reload
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000

# 5. Index a repo (first time only, downloads embedding model ~22 MB)
curl -X POST http://localhost:8000/repos \
  -H "Authorization: Bearer my_secret_token" \
  -H "Content-Type: application/json" \
  -d '{"repo_url": "https://github.com/your-org/your-repo"}'
```

### Limitations
- Single process — no concurrency under load.
- FAISS indexes stored on local disk, lost if machine is reformatted.
- Redis has no persistence — chat history lost on `docker stop redis`.

---

## Tier 1 — Docker Compose (recommended for small teams)

**Use when:** Running on a shared server or a single VM. Handles the team of 5 use case without Kubernetes complexity.

### File layout

```
project/
├── app/
├── data/
│   ├── indexes/     ← FAISS files persisted here
│   └── repos/       ← cloned git repos
├── docker-compose.yml
├── Dockerfile
└── .env
```

### Dockerfile

```dockerfile
FROM python:3.11-slim

WORKDIR /app

# Install system deps (git needed by repo_loader)
RUN apt-get update && apt-get install -y git && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Pre-download the embedding model at build time
# so the first request doesn't wait for a 22 MB download
RUN python -c "from sentence_transformers import SentenceTransformer; SentenceTransformer('all-MiniLM-L6-v2')"

COPY app/ ./app/
COPY scripts/ ./scripts/

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
```

### docker-compose.yml

```yaml
version: "3.9"

services:

  api:
    build: .
    ports:
      - "8000:8000"
    env_file: .env
    environment:
      REDIS_HOST: redis
      REDIS_PORT: 6379
      INDEXES_DIR: /data/indexes
    volumes:
      - ./data:/data          # FAISS indexes + cloned repos persist on host
      - hf_cache:/root/.cache/huggingface   # embedding model cache
    depends_on:
      redis:
        condition: service_healthy
    restart: unless-stopped

  redis:
    image: redis:7-alpine
    command: redis-server --appendonly yes   # AOF persistence — survives restarts
    ports:
      - "6379:6379"
    volumes:
      - redis_data:/data
    healthcheck:
      test: ["CMD", "redis-cli", "ping"]
      interval: 5s
      timeout: 3s
      retries: 5
    restart: unless-stopped

volumes:
  redis_data:
  hf_cache:
```

### Deploy

```bash
# Build and start
docker compose up -d --build

# Check logs
docker compose logs -f api

# Re-index a repo after deploy
curl -X POST http://your-server:8000/repos \
  -H "Authorization: Bearer $ADMIN_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"repo_url": "https://github.com/your-org/repo"}'

# Scale API workers (vertical only — single box)
docker compose up -d --scale api=1   # FAISS is not safe to share across processes
```

### Notes on worker count

FAISS `IndexFlatIP` is **not thread-safe for concurrent writes**. Keep `--workers 1` for the API process. Concurrent reads are safe. If you need more throughput, use a load balancer with multiple single-worker containers, each with a read-only copy of the index.

> Reference: [FAISS Wiki — Thread Safety](https://github.com/facebookresearch/faiss/wiki/FAQ#is-it-possible-to-search-the-index-from-multiple-threads)

---

## Tier 2 — Single VM / VPS (production-ready for small teams)

**Use when:** Running on a DigitalOcean Droplet, AWS EC2, Azure VM, or similar. Gives you HTTPS, process supervision, and log rotation.

### Recommended VM spec

| Resource | Minimum | Recommended |
|---|---|---|
| CPU | 1 vCPU | 2 vCPU |
| RAM | 2 GB | 4 GB |
| Disk | 20 GB | 40 GB SSD |
| OS | Ubuntu 22.04 LTS | Ubuntu 22.04 LTS |

The embedding model + FAISS index for 3 repos ≈ 200–500 MB RAM. The Groq call is remote so no GPU is needed.

### Stack

```
Internet → Nginx (TLS termination) → uvicorn (port 8000) → Redis (localhost)
```

### Nginx config with TLS

```nginx
server {
    listen 443 ssl;
    server_name assistant.your-team.internal;

    ssl_certificate     /etc/letsencrypt/live/assistant.your-team.internal/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/assistant.your-team.internal/privkey.pem;

    location / {
        proxy_pass         http://127.0.0.1:8000;
        proxy_set_header   Host $host;
        proxy_set_header   X-Real-IP $remote_addr;
        proxy_read_timeout 120s;   # LLM calls can be slow
    }
}

server {
    listen 80;
    server_name assistant.your-team.internal;
    return 301 https://$host$request_uri;
}
```

Get a free TLS certificate: `sudo certbot --nginx -d assistant.your-team.internal`

> Reference: [Let's Encrypt — Certbot Nginx](https://certbot.eff.org/instructions?os=ubuntuother&web=nginx)

### systemd service

```ini
# /etc/systemd/system/code-assistant.service
[Unit]
Description=GitHub Code Assistant API
After=network.target docker.service
Requires=docker.service

[Service]
WorkingDirectory=/opt/code-assistant
EnvironmentFile=/opt/code-assistant/.env
ExecStart=/usr/bin/docker compose up
ExecStop=/usr/bin/docker compose down
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl enable code-assistant
sudo systemctl start code-assistant
sudo journalctl -u code-assistant -f   # follow logs
```

---

## Tier 3 — Kubernetes (large-scale or enterprise)

**Use when:** You need horizontal scaling, rolling deploys, auto-healing, or multi-team isolation.

> For a team of 5 with 2–3 repos this tier is **over-engineered**. Include it only if you're deploying to an existing K8s cluster or expect significant growth.

### Key decisions for K8s

#### FAISS index storage

FAISS indexes must be shared across all API pods, or each pod independently re-indexes (slow). Two options:

| Option | How | Tradeoff |
|---|---|---|
| **ReadWriteMany PVC** | Mount a shared NFS/EFS volume at `/data/indexes` | Simple, works for ≤ 10 pods |
| **Replace FAISS with Qdrant** | Deploy Qdrant as a separate StatefulSet | Better at scale; Qdrant has a K8s Helm chart |

> Reference: [Qdrant Kubernetes Helm Chart](https://github.com/qdrant/qdrant-helm)

#### Redis

Use the Bitnami Redis Helm chart for production Redis with AOF persistence and optional Sentinel (HA):

```bash
helm repo add bitnami https://charts.bitnami.com/bitnami
helm install redis bitnami/redis \
  --set auth.password=$REDIS_PASSWORD \
  --set replica.replicaCount=1
```

> Reference: [Bitnami Redis Helm Chart](https://github.com/bitnami/charts/tree/main/bitnami/redis)

#### API Deployment manifest

```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: code-assistant
spec:
  replicas: 2
  selector:
    matchLabels:
      app: code-assistant
  template:
    metadata:
      labels:
        app: code-assistant
    spec:
      containers:
        - name: api
          image: your-registry/code-assistant:latest
          ports:
            - containerPort: 8000
          env:
            - name: REDIS_HOST
              value: redis-master
            - name: GROQ_API_TOKEN
              valueFrom:
                secretKeyRef:
                  name: code-assistant-secrets
                  key: groq_api_token
            - name: ADMIN_TOKEN
              valueFrom:
                secretKeyRef:
                  name: code-assistant-secrets
                  key: admin_token
            - name: INDEXES_DIR
              value: /data/indexes
          volumeMounts:
            - name: indexes
              mountPath: /data/indexes
          readinessProbe:
            httpGet:
              path: /health/ready
              port: 8000
            initialDelaySeconds: 15
            periodSeconds: 10
          livenessProbe:
            httpGet:
              path: /health/live
              port: 8000
            initialDelaySeconds: 5
            periodSeconds: 30
          resources:
            requests:
              memory: "512Mi"
              cpu: "250m"
            limits:
              memory: "2Gi"
              cpu: "1000m"
      volumes:
        - name: indexes
          persistentVolumeClaim:
            claimName: indexes-pvc
---
apiVersion: v1
kind: Service
metadata:
  name: code-assistant
spec:
  selector:
    app: code-assistant
  ports:
    - port: 80
      targetPort: 8000
```

### Secrets management

Never put `GROQ_API_TOKEN` in a ConfigMap or environment variable in plaintext in a manifest. Use:
- **Kubernetes Secrets** (base64, not encrypted but RBAC-controlled)
- **AWS Secrets Manager / Azure Key Vault** via External Secrets Operator
- **HashiCorp Vault** with the Vault Agent injector

> Reference: [External Secrets Operator](https://external-secrets.io/)

---

## CI/CD Pipeline

### GitHub Actions workflow

```yaml
# .github/workflows/deploy.yml
name: Build and Deploy

on:
  push:
    branches: [main]

jobs:
  build-and-push:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4

      - name: Log in to container registry
        uses: docker/login-action@v3
        with:
          registry: ghcr.io
          username: ${{ github.actor }}
          password: ${{ secrets.GITHUB_TOKEN }}

      - name: Build and push
        uses: docker/build-push-action@v5
        with:
          push: true
          tags: ghcr.io/${{ github.repository }}:${{ github.sha }}
          cache-from: type=gha
          cache-to: type=gha,mode=max

  deploy:
    needs: build-and-push
    runs-on: ubuntu-latest
    steps:
      - name: Deploy via SSH
        uses: appleboy/ssh-action@v1
        with:
          host: ${{ secrets.DEPLOY_HOST }}
          username: deploy
          key: ${{ secrets.DEPLOY_KEY }}
          script: |
            cd /opt/code-assistant
            docker compose pull
            docker compose up -d --no-build
```

The `data/indexes/` directory is a Docker volume on the server — it is **not** touched by the deploy pipeline. Indexes persist across deploys.

---

## Environment Variables Reference

| Variable | Required | Description | Example |
|---|---|---|---|
| `GROQ_API_TOKEN` | Yes | Groq API key | `gsk_...` |
| `ADMIN_TOKEN` | Yes (prod) | Bearer token for POST /repos | any strong random string |
| `REDIS_HOST` | No | Redis hostname | `localhost` / `redis` |
| `REDIS_PORT` | No | Redis port | `6379` |
| `INDEXES_DIR` | No | FAISS index directory | `data/indexes` |
| `CHAT_HISTORY_LIMIT` | No | Max messages per user in Redis | `20` |
| `CHAT_HISTORY_TTL` | No | Seconds before history expires | `86400` |

Generate a strong `ADMIN_TOKEN`:
```bash
python -c "import secrets; print(secrets.token_hex(32))"
```

---

## Health Checks

| Endpoint | Purpose | Expected response |
|---|---|---|
| `GET /health/live` | Liveness — is the process up? | `200 {"status": "ok"}` always |
| `GET /health/ready` | Readiness — is RAG + chat ready? | `200` after startup, `503` if init failed |

Use `/health/ready` as the K8s readiness probe and load balancer health check. Use `/health/live` as the liveness probe. This prevents traffic from reaching a pod before the FAISS indexes have loaded from disk.

---

## Backup and Disaster Recovery

| Asset | Location | Backup strategy |
|---|---|---|
| FAISS indexes | `data/indexes/` | Daily `rsync` or snapshot of the volume |
| Cloned repos | `data/repos/` | Ephemeral — re-created from `git clone` on re-index |
| Chat history | Redis | AOF (`appendonly yes`) for durability; or treat as disposable |
| Application config | `.env` | Store in a password manager or secrets vault, never in git |

The FAISS indexes are the most important asset to back up. They take minutes to regenerate but represent the embedding work for all repos. A daily snapshot of `data/indexes/` is sufficient for a team of 5.

---

## Security Checklist

- [ ] `ADMIN_TOKEN` is a random 32-byte hex string (not `my_secret_token`)
- [ ] `GROQ_API_TOKEN` is in `.env`, not committed to git — verify with `git status`
- [ ] `.env` is in `.gitignore`
- [ ] Nginx/ingress terminates TLS — API never exposed on plain HTTP externally
- [ ] Redis is not accessible from the public internet (bind to `127.0.0.1` or private network)
- [ ] Docker volumes for `data/` are on an encrypted disk or EBS volume
- [ ] `/repos` endpoint rate-limited at the Nginx layer to prevent abuse

---

## References

1. Merkel, D. (2014). **Docker: Lightweight Linux Containers for Consistent Development and Deployment**. Linux Journal. https://dl.acm.org/doi/10.5555/2600239.2600241

2. Burns, B., Grant, B., Oppenheimer, D., Brewer, E., & Wilkes, J. (2016). **Borg, Omega, and Kubernetes**. ACM Queue 14(1). https://dl.acm.org/doi/10.1145/2898442.2898444

3. FastAPI Documentation — **Deployment Concepts**. https://fastapi.tiangolo.com/deployment/concepts/

4. uvicorn Documentation — **Deployment**. https://www.uvicorn.org/deployment/

5. FAISS Wiki — **FAQ: Thread Safety**. https://github.com/facebookresearch/faiss/wiki/FAQ

6. Redis Documentation — **Persistence (AOF)**. https://redis.io/docs/management/persistence/

7. OWASP — **Docker Security Cheat Sheet**. https://cheatsheetseries.owasp.org/cheatsheets/Docker_Security_Cheat_Sheet.html

8. Let's Encrypt / Certbot — **Nginx TLS automation**. https://certbot.eff.org/

9. GitHub Actions — **Building and pushing Docker images**. https://docs.github.com/en/actions/publishing-packages/publishing-docker-images

10. Qdrant — **Kubernetes Deployment (Helm)**. https://qdrant.tech/documentation/guides/installation/#kubernetes
