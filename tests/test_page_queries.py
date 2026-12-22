"""What Activity, Account and Storage read from the records belongs to the account shown."""

import pytest

pytest.importorskip("PySide6")

from app.database.connection import utc_now
from tests.test_gui import gctx, window  # noqa: F401
from tests.test_library_numbers import add_file


@pytest.fixture
def two(gctx, window):
    db, other = gctx.db, gctx.accounts.upsert("other@example.com")
    me = gctx.accounts.get_by_identifier("me@example.com")["id"]
    for account, name in ((me, "iPhone A"), (other, "iPhone B")):
        with db.transaction() as c:
            c.execute("INSERT INTO devices(device_name, last_seen, account_id) VALUES (?,?,?)",
                      (name, utc_now(), account))
    add_file(db, other, 1, "missing")
    db.execute("UPDATE media SET quarantined_path='q' WHERE account_id=?", (other,))
    gctx.sync.create_job("verify", other)
    win = window()
    assert win.ctx.account_id == me
    return win, me, other


def cells(table):
    return [[table.item(r, c).text() for c in range(table.columnCount())] for r in range(table.rowCount())]


def test_activity_lists_the_runs_of_the_account(two):
    win, me, other = two
    page = win.pages["activity"]
    page.load()
    (run,) = cells(page.runs)
    assert run[1] == "Completed"
    assert run[4:6] == ["1", "0"] and run[2] != "—"


def test_account_and_storage_pages(two):
    win, me, other = two
    tables = [p for p in win.pages.values() if hasattr(p, "devices")]
    for p in tables:
        p.load()
        assert "iPhone B" not in [r[0] for r in cells(p.devices)]
    assert any("iPhone A" in [r[0] for r in cells(p.devices)] for p in tables)
    storage = next(p for p in win.pages.values() if hasattr(p, "quarantine"))
    storage.load()
    assert storage.quarantine.text().startswith("Damaged copies moved to Quarantine: 0 ")
    win.ctx.db.execute("UPDATE media SET quarantined_path='q' WHERE account_id=? AND id<3", (me,))
    storage.load()
    assert "Quarantine: 2 " in storage.quarantine.text()
