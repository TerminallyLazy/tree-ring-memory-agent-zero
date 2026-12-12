from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]
CORE_RELEASE_COMMIT = "e1811b4093456e8db09df31e78390e8189046d44"
NATIVE_BUNDLE_RUN = "48944346617"
BOOKWORM_IMAGE = (
    "rust:1.95-bookworm"
    "@sha256:6258907abe69656e41cd992e0b705cdcfabcbbe3db374f92ed2d47121282d4a1"
)


def _read_provenance(path: Path) -> dict[str, str]:
    return dict(
        line.split("=", maxsplit=1)
        for line in path.read_text(encoding="utf-8").splitlines()
    )


def test_manifest_declares_rust_bridge_generation():
    manifest = yaml.safe_load((ROOT / "plugin.yaml").read_text(encoding="utf-8"))
    defaults = yaml.safe_load((ROOT / "default_config.yaml").read_text(encoding="utf-8"))
    capability = json.loads((ROOT / "activation-capability.json").read_text(encoding="utf-8"))

    assert manifest["name"] == "tree_ring_memory"
    assert manifest["version"] == "3.4.3"
    assert defaults["cli"]["required_version"] == "0.15.14"
    assert defaults["coordination"]["coordinator_profiles"] == []
    assert defaults["storage"]["root"].endswith("/tree_ring_memory")
    assert defaults["storage"]["legacy_sqlite_path"].endswith("/indexes/memory.sqlite")
    assert capability == {
        "schema_version": 1,
        "kind": "tree-ring-agent-zero-plugin-capability",
        "plugin_id": "tree_ring_memory",
        "plugin_version": "3.4.3",
        "activation_protocol_version": 1,
        "tree_ring_version": {"min": "0.15.14", "minor": "0.15"},
        "enabled": True,
    }


def test_plugin_uses_hooks_without_manual_execute_script():
    assert (ROOT / "hooks.py").is_file()
    assert not (ROOT / "execute.py").exists()


def test_plugin_packages_native_agent_lifecycle_extensions():
    prompt_hook = (
        ROOT
        / "extensions/python/message_loop_prompts_after/_45_tree_ring_memory.py"
    )
    cleanup_hook = ROOT / "extensions/python/monologue_end/_45_tree_ring_memory.py"
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    normalized_readme = " ".join(readme.split())
    prompt = (ROOT / "prompts/tree-ring-memory.md").read_text(encoding="utf-8")

    assert prompt_hook.is_file()
    assert cleanup_hook.is_file()
    assert "inject_lifecycle_context" in prompt_hook.read_text(encoding="utf-8")
    assert "cleanup_lifecycle_context" in cleanup_hook.read_text(encoding="utf-8")
    assert "It does not pass a raw user prompt or chat" in normalized_readme
    assert "never starts a background recorder" in normalized_readme
    assert "zero to three concise, normal-sensitivity" in normalized_readme
    assert "never writes durable memory directly" in normalized_readme
    assert "Do not call the `preflight` tool again" in prompt
    assert "explicit diagnostic or fallback" in prompt
    assert "Before finalizing a task" in prompt
    assert "zero to three concise, normal-sensitivity" in prompt
    assert "Never invent or pad candidates" in prompt
    assert "checkpoint-provided indexed `operation_id`" in prompt
    assert "two different candidates never share a slot" in prompt
    assert "never authorizes scraping the raw prompt" in prompt


def test_release_docs_match_the_verified_v01514_bundle():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    bundled = (ROOT / "bin" / "README.md").read_text(encoding="utf-8")
    normalized_readme = " ".join(readme.split())
    normalized_bundled = " ".join(bundled.split())

    assert "Plugin `3.4.3` targets the Tree Ring `0.15`" in readme
    assert "supports `tree-ring` `0.15.14` through `0.15.x`" in readme
    assert "Activate this project" in readme
    assert "session-specific identity" in readme
    assert "does not initialize the legacy global memory root" in readme
    assert "without this plugin's activation contract cannot validate" in normalized_readme
    assert CORE_RELEASE_COMMIT in normalized_readme
    assert NATIVE_BUNDLE_RUN in normalized_readme
    assert "Plugin `3.4.3` requires Tree Ring `0.15.14` through `0.15.x`" in normalized_bundled
    assert CORE_RELEASE_COMMIT in normalized_bundled
    assert NATIVE_BUNDLE_RUN in normalized_bundled
    assert "immutable Tree Ring Memory tag `v0.15.14`" in bundled


def test_guarded_dox_minimum_matches_the_verified_bundle():
    defaults = yaml.safe_load((ROOT / "default_config.yaml").read_text(encoding="utf-8"))
    capability = json.loads(
        (ROOT / "activation-capability.json").read_text(encoding="utf-8")
    )
    bundled_versions = {
        _read_provenance(ROOT / "bin" / target / "PROVENANCE.txt")[
            "binary_version"
        ]
        for target in ("linux-aarch64", "linux-x86_64")
    }

    assert defaults["cli"]["required_version"] == "0.15.14"
    assert capability["tree_ring_version"]["min"] == "0.15.14"
    assert bundled_versions == {"tree-ring 0.15.14"}


def test_v01514_bundle_workflow_is_manual_and_resolves_the_release_tag_at_runtime():
    workflow = (ROOT / ".github" / "workflows" / "build-bundled-binaries.yml").read_text(
        encoding="utf-8"
    )
    stager_path = ROOT / "scripts" / "stage-v01514-bundled-binaries.sh"
    stager = stager_path.read_text(
        encoding="utf-8"
    )

    assert "workflow_dispatch:" in workflow
    assert "pull_request:" not in workflow
    assert "TREE_RING_RELEASE_TAG: v0.15.14" in workflow
    assert f"TREE_RING_RELEASE_COMMIT: {CORE_RELEASE_COMMIT}" in workflow
    assert 'test "$head_commit" = "$TREE_RING_RELEASE_COMMIT"' in workflow
    assert "TREE_RING_RELEASE_VERSION: 0.15.14" in workflow
    assert 'ref: ${{ env.TREE_RING_RELEASE_TAG }}' in workflow
    assert 'tag_commit="$(git rev-list -n 1 "$TREE_RING_RELEASE_TAG")"' in workflow
    assert 'echo "source_commit=$(git rev-parse HEAD)"' in workflow
    assert "--test harness_activation_acceptance" in workflow
    assert "--test agent_zero_capability_acceptance" in workflow
    assert "-p tree-ring-memory-sqlite --lib dox" in workflow
    assert "actions::adapters::tests" in workflow
    assert "tree-ring capture --help" in workflow
    assert 'echo "capture_command=verified"' in workflow
    assert "tree-ring-v0.15.14-${{ matrix.target }}" in workflow
    assert "v0.13.0" not in workflow
    assert "v0.15.4" not in workflow
    assert "EXPECTED_TAG=v0.15.14" in stager
    assert "EXPECTED_VERSION='tree-ring 0.15.14'" in stager
    assert "v0.15.4" not in stager
    assert "require_provenance capture_command verified" in stager
    assert "require_provenance dox_source_guard verified" in stager
    assert "require_provenance agent_zero_activation verified" in stager
    assert "verify-activation-pair.py upstream/target/release/tree-ring" in workflow
    assert "artifacts were built from different Tree Ring commits" in stager
    assert stager_path.is_file()
    assert not (ROOT / "scripts" / "stage-v0154-bundled-binaries.sh").exists()


def test_bundled_linux_binaries_match_declared_checksums():
    checksum_lines = (ROOT / "bin" / "SHA256SUMS").read_text(encoding="utf-8").splitlines()
    checksums = {path: digest for digest, path in (line.split(maxsplit=1) for line in checksum_lines)}
    assert set(checksums) == {
        "bin/linux-aarch64/tree-ring",
        "bin/linux-x86_64/tree-ring",
    }

    for target in ("linux-aarch64", "linux-x86_64"):
        relative = f"bin/{target}/tree-ring"
        binary = ROOT / relative
        assert binary.is_file()
        assert os.access(binary, os.X_OK)
        with binary.open("rb") as handle:
            assert hashlib.file_digest(handle, "sha256").hexdigest() == checksums[relative]


def test_bundled_linux_binaries_have_v01514_native_build_provenance():
    expected = {
        "linux-aarch64": ("ubuntu-24.04-arm", "aarch64"),
        "linux-x86_64": ("ubuntu-24.04", "x86_64"),
    }

    for target, (runner, machine) in expected.items():
        provenance = _read_provenance(ROOT / "bin" / target / "PROVENANCE.txt")
        assert provenance["source_repository"] == (
            "https://github.com/TerminallyLazy/Tree-Ring-Memory"
        )
        assert provenance["source_tag"] == "v0.15.14"
        assert provenance["source_commit"] == CORE_RELEASE_COMMIT
        assert provenance["build_image"] == BOOKWORM_IMAGE
        assert provenance["runner"] == runner
        assert provenance["machine"] == machine
        assert provenance["binary_version"] == "tree-ring 0.15.14"
        assert provenance["capture_command"] == "verified"
        assert provenance["dox_source_guard"] == "verified"
        assert provenance["agent_zero_activation"] == "verified"
        required_glibc = tuple(
            int(component)
            for component in provenance["maximum_required_glibc"]
            .removeprefix("GLIBC_")
            .split(".")
        )
        assert required_glibc <= (2, 36)
