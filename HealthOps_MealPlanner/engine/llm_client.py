#!/usr/bin/env python3
"""
Local-First LLM Client for Health-Ops
Prioritized Architecture (runs seamlessly on a single machine or across LAN/VPN):
  1. OPTIONAL REMOTE LLM: OpenAI-compatible gateway when `remote_llm_url` is configured
  2. LOCAL SLM: On-device Ollama / OpenAI-compatible server (http://127.0.0.1:11434)
     - Models: qwen2.5:3b, llama3.2:1b
  3. DETERMINISTIC: Intelligent local heuristic rotation
Zero external cloud or closed-API dependencies.
"""

import os
import json
import logging
import requests
import yaml
from typing import Dict, Any, List, Optional

logger = logging.getLogger("HealthOps.LLM")

CONFIG_PATH = os.environ.get("CONFIG_PATH", "/opt/health-ops/config/config.yaml")


def get_config() -> Dict[str, Any]:
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, "r") as f:
            return yaml.safe_load(f) or {}
    return {}


class LocalLLMClient:
    def __init__(
        self,
        remote_url: Optional[str] = None,
        local_url: Optional[str] = None,
        timeout: int = 20,
    ):
        cfg = get_config()
        net = cfg.get("network", {})
        self.local_url = (
            local_url
            or net.get("local_llm_url")
            or "http://127.0.0.1:11434"
        ).rstrip("/")
        configured_remote = (
            remote_url
            or net.get("remote_llm_url")
            or ""
        ).strip()
        self.remote_urls = [configured_remote.rstrip("/")] if configured_remote else []
        self.timeout = timeout
        self.primary_local_model = net.get("local_llm_model", "qwen2.5:3b")
        self.secondary_local_model = "llama3.2:1b"
        self.remote_model = net.get("remote_llm_model", "apple-intelligence")
        self._remote_active_url: Optional[str] = None
        self._remote_failed = not bool(self.remote_urls)
        self._local_failed = False

    def _resolve_remote_url(self) -> Optional[str]:
        if self._remote_active_url:
            return self._remote_active_url
        if self._remote_failed:
            return None
        for base in self.remote_urls:
            try:
                r = requests.get(f"{base}/health", timeout=1.2)
                if r.status_code == 200:
                    self._remote_active_url = base
                    return base
            except requests.exceptions.RequestException:
                continue
        self._remote_failed = True
        return None

    def chat_completion(self, messages: List[Dict[str, str]], model: Optional[str] = None, temperature: float = 0.3) -> Optional[str]:
        # ---------------------------------------------------------
        # TIER 1 (OPTIONAL): Configured Remote LLM Gateway
        # ---------------------------------------------------------
        remote_base = self._resolve_remote_url()
        if remote_base:
            remote_endpoint = f"{remote_base}/v1/chat/completions"
            remote_payload = {
                "model": self.remote_model,
                "messages": messages,
                "temperature": temperature
            }
            try:
                logger.info("Routing prompt to remote LLM (%s)...", remote_base)
                resp = requests.post(remote_endpoint, json=remote_payload, timeout=self.timeout)
                if resp.status_code == 200:
                    data = resp.json()
                    choices = data.get("choices", [])
                    if choices:
                        content = choices[0].get("message", {}).get("content", "").strip()
                        if content:
                            logger.info("✅ Generated via remote LLM")
                            return content
                logger.warning("Remote LLM returned status %s: %s", resp.status_code, resp.text[:200])
            except requests.exceptions.ReadTimeout as e:
                logger.warning("Remote LLM timed out after %ss (%s); falling back to local SLM.", self.timeout, e)
            except requests.exceptions.RequestException as e:
                logger.warning("Remote LLM unavailable (%s). Falling back to local SLM.", e)
                self._remote_active_url = None
                self._remote_failed = True

        # ---------------------------------------------------------
        # TIER 2: On-Device Local Ollama / OpenAI-Compatible SLM
        # ---------------------------------------------------------
        if not self._local_failed:
            target_local_model = model or self.primary_local_model
            local_endpoint = f"{self.local_url}/v1/chat/completions"
            local_payload = {
                "model": target_local_model,
                "messages": messages,
                "temperature": temperature
            }
            try:
                logger.info("Routing prompt to local on-device SLM (%s)...", target_local_model)
                resp = requests.post(local_endpoint, json=local_payload, timeout=min(self.timeout, 15))
                if resp.status_code == 200:
                    data = resp.json()
                    choices = data.get("choices", [])
                    if choices:
                        content = choices[0].get("message", {}).get("content", "").strip()
                        if content:
                            logger.info("✅ Generated via local on-device SLM (%s)", target_local_model)
                            return content
            except requests.exceptions.RequestException as e:
                logger.info("Local on-device %s busy/unreachable (%s).", target_local_model, e)
                self._local_failed = True

        return None

    def generate(self, prompt: str, system_prompt: str = "") -> Optional[str]:
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})
        return self.chat_completion(messages)
