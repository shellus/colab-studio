# 项目级凭证：gcloud 配置与 ADC 都放在 COLAB_STUDIO_HOME 目录内，不读写本机全局 ~/.config/gcloud
COLAB_STUDIO_CODE_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export COLAB_STUDIO_HOME="${COLAB_STUDIO_HOME:-$COLAB_STUDIO_CODE_ROOT}"
export CLOUDSDK_CONFIG="$COLAB_STUDIO_HOME/.gcloud"
export GOOGLE_APPLICATION_CREDENTIALS="$CLOUDSDK_CONFIG/application_default_credentials.json"

# 优先从 config.yaml 读取代理，回退到 .env
if [[ -f "$COLAB_STUDIO_HOME/config.yaml" ]]; then
  eval "$(python3 - "$COLAB_STUDIO_HOME/config.yaml" <<'PY'
import shlex, sys, yaml
try:
    cfg = yaml.safe_load(open(sys.argv[1])) or {}
except Exception:
    cfg = {}
proxy = cfg.get("proxy") or {}
mapping = {
    "HTTP_PROXY": proxy.get("http") or "",
    "HTTPS_PROXY": proxy.get("https") or "",
    "ALL_PROXY": proxy.get("all") or "",
    "NO_PROXY": proxy.get("no_proxy") or "",
}
for k, v in mapping.items():
    if v:
        print(f"export {k}={shlex.quote(str(v))}")
        print(f"export {k.lower()}={shlex.quote(str(v))}")
PY
)"
elif [[ -f "$COLAB_STUDIO_HOME/.env" ]]; then
  set -a; source "$COLAB_STUDIO_HOME/.env"; set +a
  export http_proxy="${HTTP_PROXY:-}" https_proxy="${HTTPS_PROXY:-}" all_proxy="${ALL_PROXY:-}" no_proxy="${NO_PROXY:-}"
fi
