#!/bin/bash
# Sandbox entry: set the egress allowlist (if the step has network at all),
# then drop to the unprivileged user with no capabilities and run the step.
#
# JARVIS_EGRESS=agent     -> only the Claude API (web search runs on Anthropic's side)
# JARVIS_EGRESS=packages  -> only the Python package index (installing, pip-audit)
# unset                   -> the container was started with --network none
set -euo pipefail

allow_domains() {
  ipset create allowed hash:net -exist
  for domain in "$@"; do
    for ip in $(dig +short A "$domain" | grep -E '^[0-9.]+$'); do
      ipset add allowed "$ip" -exist
    done
  done
  iptables -F OUTPUT
  iptables -A OUTPUT -o lo -j ACCEPT
  iptables -A OUTPUT -p udp --dport 53 -j ACCEPT
  iptables -A OUTPUT -p tcp --dport 53 -j ACCEPT
  iptables -A OUTPUT -m state --state ESTABLISHED,RELATED -j ACCEPT
  iptables -A OUTPUT -p tcp --dport 443 -m set --match-set allowed dst -j ACCEPT
  iptables -P OUTPUT DROP
  ip6tables -P OUTPUT DROP 2>/dev/null || true
  # Prove it: anything else must be unreachable.
  if curl --silent --max-time 5 https://example.com >/dev/null 2>&1; then
    echo "sandbox: egress allowlist is not effective" >&2
    exit 97
  fi
}

case "${JARVIS_EGRESS:-}" in
  agent) allow_domains api.anthropic.com ;;
  packages) allow_domains pypi.org files.pythonhosted.org ;;
  "") ;;
  *) echo "sandbox: unknown egress ${JARVIS_EGRESS}" >&2; exit 98 ;;
esac

exec setpriv --reuid=builder --regid=builder --init-groups \
  --inh-caps=-all --bounding-set=-all --no-new-privs -- "$@"
