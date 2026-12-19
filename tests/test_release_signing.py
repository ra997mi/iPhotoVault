"""The installer reopens the app only after an update's silent install, and every release
carries a signed checksum file (the app refuses updates without one)."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_installer_relaunches_only_on_request():
    iss = (ROOT / "installer" / "PhotoVault.iss").read_text("utf-8")
    assert "Check: IsRelaunch" in iss and "{param:RELAUNCH|0}" in iss and "WizardSilent" in iss
    # the normal "Open iPhotoVault" choice after a manual install is unchanged
    assert 'Description: "Open iPhotoVault"; Flags: nowait postinstall skipifsilent' in iss


def test_release_is_signed():
    wf = (ROOT / ".github" / "workflows" / "build-windows.yml").read_text("utf-8")
    assert "scripts/sign_release.py dist" in wf
    assert "UPDATE_SIGNING_KEY: ${{ secrets.UPDATE_SIGNING_KEY }}" in wf
    assert "dist/SHA256SUMS.txt\n" in wf and "dist/SHA256SUMS.txt.sig" in wf
    # signing happens before the release is published
    assert wf.index("sign_release.py") < wf.index("Publish the release")
    # the shipped key must accept the signature, or no copy could ever update
    assert "verify_sums(" in wf and wf.index("verify_sums(") < wf.index("Publish the release")


def test_every_shipped_update_key_loads():
    from app.updates.keys import PUBLIC_KEYS
    from app.updates.verify import _load_key
    assert all(_load_key(k) is not None for k in PUBLIC_KEYS)
