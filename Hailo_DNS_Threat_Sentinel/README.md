# Hailo-8 AI Threat Sentinel

A lightweight, single-host Prometheus exporter and HTTP API that tails **Pi-hole v6** DNS queries (`pihole-FTL.db`, read-only) to flag high-entropy DGA (Domain Generation Algorithm) and DNS-tunneling queries.

Optionally accelerates tensor telemetry on a **Hailo-8 NPU** (`/dev/hailo0`) using shared multi-process HailoRT scheduling (`ROUND_ROBIN` / `SHARED`), and gracefully falls back to CPU lexical & Shannon-entropy scoring when HailoRT is not present.

---

## Exported Metrics (`:9129/metrics`)

- `hailo_npu_online` — NPU availability (`1` = online, `0` = offline)
- `hailo_npu_temperature_celsius` — Live Hailo-8 `ts0` chip temperature (°C)
- `hailo_npu_tops_capacity` — Rated NPU compute (`26.0` TOPS when active)
- `hailo_npu_inference_latency_ms` — Tensor inference latency in milliseconds
- `hailo_hardware_inferences_total` — Cumulative Hailo inferences processed
- `chroma_vector_documents_total` — Optional ChromaDB collection document count (when `CHROMA_COUNT_URL` is configured)
- `dns_threat_analyzed_total` — Total DNS queries analyzed
- `dns_threat_dga_suspicious_total` — Queries exceeding the anomaly threshold (`score >= 0.75`)
- `dns_threat_entropy_max` — Peak observed domain Shannon entropy

## HTTP Endpoints

- `GET /metrics` — Prometheus metrics endpoint
- `GET /threats` — Recent suspicious detections (`recent_threats` or last 24h from `pihole-FTL.db`)
- `GET /history` — Top 50 historical suspicious domains from the past 24h
- `GET /whitelist` — Active whitelist suffixes (built-in CDNs + `whitelist.txt`)
- `POST /whitelist` — Append a domain or suffix (`{"domain": "example.com"}`) to `whitelist.txt`
- `POST /reset` — Reset `dns_threat_dga_suspicious_total` to `0`

---

## Configuration (Environment Variables)

Works out of the box on a single Pi-hole host; override any path or port via environment variables:

| Variable | Default | Description |
| :--- | :--- | :--- |
| `BIND_HOST` | `127.0.0.1` | HTTP listen address |
| `DNS_THREAT_PORT` | `9129` | HTTP listen port |
| `PIHOLE_FTL_DB` | `/opt/services/pihole/etc-pihole/pihole-FTL.db` | Path to Pi-hole `pihole-FTL.db` (e.g., `/etc/pihole/pihole-FTL.db`) |
| `HAILO_MODEL_PATH` | `/usr/share/hailo-models/yolov8s_h8.hef` | `.hef` model loaded onto `/dev/hailo0` |
| `DNS_THREAT_WHITELIST` | `./whitelist.txt` | Persistent high-entropy domain whitelist |
| `DNS_THREAT_LOG` | `./threat_history.jsonl` | JSONL log of flagged events |
| `CHROMA_COUNT_URL` | `""` *(disabled)* | Optional ChromaDB `/count` API URL |

---

## Quick Start

### 1. Whitelist Noisy Benign Domains

Copy the example whitelist (`whitelist.txt` and `threat_history.jsonl` are excluded in `.gitignore`):

```bash
cp whitelist.txt.example whitelist.txt
```

Built-in exemptions already ignore `.local`, `.lan`, `.invalid`, `.arpa`, and standard CDN suffixes (`cloudfront.net`, `akamaiedge.net`, `akadns.net`, etc.). You can inspect or update the live service with the CLI helper:

```bash
./dns_threat_manager.py list
./dns_threat_manager.py whitelist example-cdn.com
./dns_threat_manager.py reset
```

*(Set `DNS_THREAT_SSH_HOST=user@host` if running `dns_threat_manager.py` remotely from a workstation.)*

### 2. Run Directly or via Systemd

```bash
export PIHOLE_FTL_DB=/etc/pihole/pihole-FTL.db
python3 dns_threat_classifier.py
```

For systemd deployments, edit `systemd/dns-threat-sentinel.service` (`User=`, `WorkingDirectory=`, `PIHOLE_FTL_DB=`), copy it to `/etc/systemd/system/`, and scrape `localhost:9129` in `prometheus.yml`:

```yaml
- job_name: dns_threat
  static_configs:
    - targets: ['localhost:9129']
```
