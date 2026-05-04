# Deployment Guide — GitHub Code Assistant

Step-by-step instructions to host the assistant for free for your team.

**Recommended stack (all free):**

| Component | Where it runs |
|---|---|
| FastAPI backend + Redis | Oracle Cloud Always Free VM |
| Streamlit UI | Streamlit Community Cloud |
| LLM inference | Groq Cloud (free tier) |
| Domain + TLS | Cloudflare (free plan) |

Estimated time: **45–60 minutes** on first setup.

---

## Prerequisites

You need accounts on three free services. Create them before starting:

1. **Oracle Cloud** — https://cloud.oracle.com (free forever, no credit card required after signup)
2. **Groq Console** — https://console.groq.com (get your `GROQ_API_TOKEN`)
3. **GitHub** — your code must be in a GitHub repository
4. **Streamlit Community Cloud** — https://streamlit.io/cloud (sign in with GitHub)

---

## Part 1 — Push Code to GitHub

Skip if your code is already in a GitHub repo.

```bash
# From your project root
git init
git add .
git commit -m "initial commit"

# Create a repo at github.com, then:
git remote add origin https://github.com/YOUR_USERNAME/github-code-assistant.git
git branch -M main
git push -u origin main
```

Make sure `.gitignore` contains `.env` — never push your secrets.

---

## Part 2 — Oracle Cloud VM (Backend + Redis)

### 2.1 Create a free VM

1. Log in to https://cloud.oracle.com
2. Navigate to **Compute → Instances → Create Instance**
3. Set the following:
   - **Name:** `code-assistant`
   - **Image:** `Canonical Ubuntu 22.04`
   - **Shape:** `VM.Standard.E2.1.Micro` ← this is the Always Free shape
   - **Networking:** Create a new VCN, allow public IP
4. Under **Add SSH keys** — upload your public key (`~/.ssh/id_rsa.pub`) or generate a new pair and download it
5. Click **Create**

Wait ~2 minutes for the VM to start. Note the **Public IP address** shown in the instance details.

### 2.2 Open ports in the firewall

Oracle Cloud has two firewalls: the OS firewall and the VCN security list. Both must allow port 8000.

**VCN Security List (Oracle console):**
1. Go to **Networking → Virtual Cloud Networks → your VCN → Security Lists → Default**
2. Click **Add Ingress Rules**
3. Add: Source `0.0.0.0/0`, Protocol `TCP`, Port `8000`
4. Add: Source `0.0.0.0/0`, Protocol `TCP`, Port `443` (for HTTPS later)

**OS firewall (SSH into the VM):**
```bash
ssh ubuntu@YOUR_VM_IP

sudo iptables -I INPUT -p tcp --dport 8000 -j ACCEPT
sudo iptables -I INPUT -p tcp --dport 443 -j ACCEPT
sudo netfilter-persistent save
```

### 2.3 Install Docker

```bash
ssh ubuntu@YOUR_VM_IP

# Install Docker
curl -fsSL https://get.docker.com | sh
sudo usermod -aG docker ubuntu

# Install docker compose plugin
sudo apt-get install -y docker-compose-plugin

# Apply group change (or log out and back in)
newgrp docker

# Verify
docker --version
docker compose version
```

### 2.4 Clone the repo onto the VM

```bash
# Still SSH'd into the VM
git clone https://github.com/YOUR_USERNAME/github-code-assistant.git
cd github-code-assistant
```

### 2.5 Create the .env file on the VM

```bash
nano .env
```

Paste and fill in:

```env
GROQ_API_TOKEN=gsk_your_token_here
ADMIN_TOKEN=generate_a_strong_random_string_here
REDIS_HOST=redis
REDIS_PORT=6379
INDEXES_DIR=data/indexes
CHAT_HISTORY_LIMIT=20
CHAT_HISTORY_TTL=86400
```

Generate a strong `ADMIN_TOKEN`:
```bash
python3 -c "import secrets; print(secrets.token_hex(32))"
```

Save and exit nano: `Ctrl+X → Y → Enter`

### 2.6 Build and start the application

```bash
# First run takes 3–5 minutes (builds Docker image, downloads embedding model)
docker compose up -d --build

# Watch startup logs
docker compose logs -f api
```

Wait until you see:
```
INFO  code-assistant  ChatHandler ready — all systems go
```

### 2.7 Verify it works

```bash
# From the VM
curl http://localhost:8000/health/live
# Expected: {"status":"ok"}

curl http://localhost:8000/repos
# Expected: {"repos":[]}
```

From your laptop:
```bash
curl http://YOUR_VM_IP:8000/health/live
# Expected: {"status":"ok"}
```

### 2.8 Index your first repo

```bash
curl -X POST http://YOUR_VM_IP:8000/repos \
  -H "Authorization: Bearer YOUR_ADMIN_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"repo_url": "https://github.com/YOUR_ORG/YOUR_REPO"}'
```

Expected response (after 1–3 minutes):
```json
{"repo": "your-repo", "chunks_indexed": 2375}
```

---

## Part 3 — Streamlit UI on Streamlit Community Cloud

### 3.1 Add API_BASE to Streamlit secrets

The UI needs to know where the backend is. Add this to your GitHub repo as a Streamlit secret (not in the code).

### 3.2 Deploy

1. Go to https://streamlit.io/cloud
2. Click **New app**
3. Select your GitHub repo
4. Set **Main file path:** `ui/app.py`
5. Click **Advanced settings → Secrets** and add:
   ```toml
   API_BASE = "http://YOUR_VM_IP:8000"
   ```
6. Click **Deploy**

Streamlit gives you a public URL like `https://your-app.streamlit.app`.

### 3.3 Update ui/app.py to read from secrets

The UI already reads `API_BASE` from the environment:
```python
API_BASE = os.getenv("API_BASE", "http://localhost:8000")
```

Streamlit Community Cloud injects secrets as environment variables automatically. No code change needed.

---

## Part 4 — Optional: Custom Domain + HTTPS (Cloudflare)

Skip this if you are happy with the raw IP address.

### 4.1 Point your domain at the VM

1. Buy a cheap domain or use one you own
2. Add the domain to Cloudflare (free plan at cloudflare.com)
3. Create an **A record**: `assistant.your-team.com → YOUR_VM_IP`
4. Set proxy status to **DNS only** (grey cloud) for now

### 4.2 Install Nginx + Certbot on the VM

```bash
ssh ubuntu@YOUR_VM_IP

sudo apt-get install -y nginx certbot python3-certbot-nginx

# Create Nginx config
sudo nano /etc/nginx/sites-available/code-assistant
```

Paste:
```nginx
server {
    listen 80;
    server_name assistant.your-team.com;

    location / {
        proxy_pass         http://127.0.0.1:8000;
        proxy_set_header   Host $host;
        proxy_set_header   X-Real-IP $remote_addr;
        proxy_read_timeout 120s;
    }
}
```

```bash
sudo ln -s /etc/nginx/sites-available/code-assistant /etc/nginx/sites-enabled/
sudo nginx -t
sudo systemctl reload nginx

# Get a free TLS certificate
sudo certbot --nginx -d assistant.your-team.com
```

Certbot auto-renews. Your API is now at `https://assistant.your-team.com`.

Update the Streamlit secret to use the domain:
```toml
API_BASE = "https://assistant.your-team.com"
```

---

## Part 5 — Sharing with Your Team

Once deployed, share two things:

**For asking questions (everyone):**
```
https://your-app.streamlit.app
```

**For indexing new repos (admin only):**
```bash
curl -X POST https://assistant.your-team.com/repos \
  -H "Authorization: Bearer YOUR_ADMIN_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"repo_url": "https://github.com/your-org/your-repo"}'
```

Only share the `ADMIN_TOKEN` with people who should be allowed to index repos. Everyone else just uses the Streamlit UI.

---

## Maintenance

### Re-index a repo after new commits

```bash
curl -X POST https://assistant.your-team.com/repos \
  -H "Authorization: Bearer YOUR_ADMIN_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"repo_url": "https://github.com/your-org/your-repo"}'
```

Run this whenever significant code is merged. The index is rebuilt from scratch — no stale chunks.

### Update the application

```bash
ssh ubuntu@YOUR_VM_IP
cd github-code-assistant

git pull
docker compose up -d --build

# Verify
docker compose logs -f api
```

### Check running containers

```bash
docker compose ps
# Both "api" and "redis" should show "Up"
```

### View logs

```bash
docker compose logs -f api      # FastAPI logs
docker compose logs -f redis    # Redis logs
```

### Restart after a VM reboot

Docker Compose services are set to `restart: unless-stopped` — they start automatically when the VM reboots. No manual action needed.

### Back up FAISS indexes

The indexes live in a Docker named volume (`indexes_data`). Back up with:
```bash
docker run --rm \
  -v github-code-assistant_indexes_data:/data \
  -v $(pwd):/backup \
  ubuntu tar czf /backup/indexes_backup.tar.gz /data
```

---

## Troubleshooting

| Problem | Fix |
|---|---|
| `curl: connection refused` on port 8000 | Check Oracle VCN security list has port 8000 open AND `sudo iptables -I INPUT -p tcp --dport 8000 -j ACCEPT` was run |
| `docker compose up` fails with OOM | The free VM has 1 GB RAM. Close all other processes: `sudo systemctl stop snapd` saves ~200 MB |
| Streamlit shows "Server offline" | The VM may have rebooted. SSH in and run `docker compose up -d` |
| `POST /repos` times out | First-time model download is slow on a 1 GB RAM VM. Wait 5 minutes. Check `docker compose logs -f api` |
| Redis data lost after reboot | Confirm `docker-compose.yml` has `command: redis-server --appendonly yes` and the `redis_data` named volume |

---

## Free Tier Limits Reference

| Service | Free limit | Your usage estimate |
|---|---|---|
| Oracle VM | Always free, 1 GB RAM, 50 GB disk | ~500 MB RAM used |
| Groq API | 14,400 req/day, 30 req/min | 5 people × 20 q/day = 100 req/day |
| Streamlit Community Cloud | Unlimited public apps | 1 app |
| Cloudflare DNS | Unlimited | 1 domain |
