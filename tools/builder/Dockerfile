# JARVIS builder sandbox: the coding agent and candidate tests run here, never
# on the owner's PC itself. Built by the builder from main (trusted) only.
#
# What the container never gets: E:\Jarvis or any JARVIS data folder, the
# production checkout or its .git, the owner's credentials (the coding agent
# alone gets its Claude token), the host network beyond an allowlist.
FROM python:3.11-slim-bookworm

ARG CLAUDE_CODE_VERSION=2.1.358
ARG RUFF_VERSION=0.16.5
ARG PIP_AUDIT_VERSION=2.10.1
ARG OPA_VERSION=v1.0.1
ARG OPA_SHA256=6d81be862e412af910eacfad489e3d77afbfcf4b958ea4e839b7f38c9eec4d87

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      git ca-certificates curl iptables ipset dnsutils util-linux nodejs npm \
      build-essential libportaudio2 \
 && rm -rf /var/lib/apt/lists/*

RUN npm install -g "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}" \
 && python -m pip install --no-cache-dir "ruff==${RUFF_VERSION}" "pip-audit==${PIP_AUDIT_VERSION}" \
 && curl --fail --silent --show-error --location \
      "https://openpolicyagent.org/downloads/${OPA_VERSION}/opa_linux_amd64_static" \
      --output /usr/local/bin/opa \
 && echo "${OPA_SHA256}  /usr/local/bin/opa" | sha256sum --check \
 && chmod 0755 /usr/local/bin/opa

RUN useradd --create-home --uid 1000 builder \
 && git config --system --add safe.directory "*"
COPY entry.sh /usr/local/bin/jarvis-sandbox-entry
COPY agent-run.sh /usr/local/bin/jarvis-agent-run
RUN chmod 0755 /usr/local/bin/jarvis-sandbox-entry /usr/local/bin/jarvis-agent-run

ENV JARVIS_TEST_OPA_BINARY=/usr/local/bin/opa \
    CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1 \
    DISABLE_TELEMETRY=1 \
    DISABLE_ERROR_REPORTING=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /work
ENTRYPOINT ["/usr/local/bin/jarvis-sandbox-entry"]
