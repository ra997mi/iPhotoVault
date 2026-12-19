from app.updates.release import latest_release, parse_version

BASE = "https://github.com/ra997mi/iPhotoVault/releases/download"


def payload(tag):
    ver = tag[1:]
    names = [f"iPhotoVault-Setup-{ver}.exe", "SHA256SUMS.txt", "SHA256SUMS.txt.sig"]
    return {
        "tag_name": tag,
        "draft": False,
        "prerelease": False,
        "body": "Notes",
        "html_url": f"https://github.com/ra997mi/iPhotoVault/releases/tag/{tag}",
        "assets": [{"name": n, "browser_download_url": f"{BASE}/{tag}/{n}"} for n in names],
    }


def test_parse_version():
    assert parse_version("v1.2.3") == (1, 2, 3)
    assert parse_version("v1.10.0") > parse_version("v1.9.9")
    for bad in ("1.2.3", "v1.2", "v1.2.3-beta", "v1.2.3.4", ""):
        assert parse_version(bad) is None


def test_newer_release_is_offered():
    r = latest_release(payload("v1.1.0"), "1.0.0")
    assert r.version == "1.1.0" and r.setup_name == "iPhotoVault-Setup-1.1.0.exe"
    assert r.notes == "Notes" and r.page_url.endswith("/tag/v1.1.0")
    assert r.sums_url.endswith("/SHA256SUMS.txt") and r.sig_url.endswith("/SHA256SUMS.txt.sig")


def test_same_older_draft_prerelease_not_offered():
    assert latest_release(payload("v1.0.0"), "1.0.0") is None
    assert latest_release(payload("v0.9.0"), "1.0.0") is None
    assert latest_release({**payload("v1.1.0"), "draft": True}, "1.0.0") is None
    assert latest_release({**payload("v1.1.0"), "prerelease": True}, "1.0.0") is None


def test_release_without_signed_sums_is_not_offered():
    p = payload("v1.1.0")
    p["assets"] = [a for a in p["assets"] if not a["name"].endswith(".sig")]
    assert latest_release(p, "1.0.0") is None


def test_asset_from_elsewhere_is_refused():
    p = payload("v1.1.0")
    p["assets"][0]["browser_download_url"] = "https://evil.example/x.exe"
    assert latest_release(p, "1.0.0") is None


def test_garbage_payload_is_not_offered():
    assert latest_release({}, "1.0.0") is None
    assert latest_release({**payload("v1.1.0"), "assets": None}, "1.0.0") is None
