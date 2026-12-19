import pytest

from app.security.icloudpd_guard import (FORBIDDEN_OPTIONS, UnsafeIcloudpdArgument,
                                         is_supported_version, parse_version, validate_args)

SAFE = ["--username", "me@example.com", "--directory", "D:\\PhotoVault\\Photos",
        "--cookie-directory", "C:\\x\\Session", "--size", "original", "--xmp-sidecar",
        "--password-provider", "console", "keyring", "--mfa-provider", "console",
        "--folder-structure", "{:%Y/%Y-%m}", "--no-progress-bar"]


def test_safe_command_passes():
    assert validate_args(SAFE) == SAFE


@pytest.mark.parametrize("opt", sorted(FORBIDDEN_OPTIONS))
def test_every_forbidden_option_blocked(opt):
    with pytest.raises(UnsafeIcloudpdArgument):
        validate_args(SAFE + [opt, "1"])


@pytest.mark.parametrize("args", [
    ["--auto-delete"], ["--keep-icloud-recent-days=0"], ["--delete-after-download"],
    ["--password-provider", "parameter"], ["--password-provider=webui"],
    ["--password-provider", "console", "parameter"], ["--mfa-provider", "webui"],
    ["-p", "hunter2"], ["--webui-host", "0.0.0.0"],
])
def test_dangerous_examples(args):
    with pytest.raises(UnsafeIcloudpdArgument):
        validate_args(args)


def test_version_parsing():
    out = "Version:1.36.2, commit sha:7c6eb78, commit timestamp:Sat Dec 12 13:51:45 2026 UTC"
    assert parse_version(out) == (1, 36, 2)
    assert is_supported_version((1, 36, 2))
    assert not is_supported_version((1, 20, 0))
    assert parse_version("garbage") is None and not is_supported_version(None)


def test_version_parsing_direct_binary_output():
    # the engine run directly prints lower-case "version:" (seen in the packaged build)
    assert parse_version("version:1.36.2, commit sha:7c6eb78, commit timestamp:x") == (1, 36, 2)
