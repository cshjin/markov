"""Frozen shared-only prompt contract for the pinned OpenCode V2 generation endpoint."""

import json
from typing import Any

from markov.providers import SYSTEM, included_skills, prompt_context
from markov.security import sha256


def native_prompt(package: dict[str, Any]) -> dict[str, Any]:
    manifest = package["manifest"]
    system = (
        SYSTEM + "\nWorking instructions: " + manifest["agent"].get("instructions", "") + "\n\n"
    )
    context = prompt_context(package, system, None)
    prompt = system + json.dumps(context, ensure_ascii=False)
    citations = {source["path"] for source in context["sources"]} | {"checkpoint"}
    citations |= {f"decision:{item['id']}" for item in manifest["decisions"]}
    citations |= {f"response:{item['request_id']}" for item in manifest.get("human_responses", [])}
    citations |= {f"annotation:{item['id']}" for item in manifest.get("research_annotations", [])}
    if manifest.get("source_comment") and manifest["source_comment"].get("id"):
        citations.add(f"comment:{manifest['source_comment']['id']}")
    return {
        "protocol": "opencode-v2.2.5/stateless-generation",
        "prompt": prompt,
        "prompt_sha256": sha256(prompt),
        "max_duration_seconds": manifest["limits"]["max_runtime_seconds"],
        "max_output_chars": manifest["limits"].get("max_output_chars", 100000),
        "output_token_policy": "native_provider_configuration",
        "model_usage": "unknown_until_reported",
        "citation_paths": sorted(citations),
        "omitted_sources": len(context["omitted"]),
        "omitted": context["omitted"],
        "skills_included": included_skills(context, package),
    }
