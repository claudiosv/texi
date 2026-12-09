"""`texi sync` retries checksum mismatches against a newer index when the old one was cached."""

from pathlib import Path

import pytest

from texi import archive, env_setup, lsr, tlpdb

TEXT = "name texlive-scripts\ncategory TLCore\nrevision 1\n"


class _Prog:
    def on_progress(self, *args: object) -> None:
        pass


def _db(*, from_cache: bool) -> tlpdb.Tlpdb:
    db = tlpdb.parse_tlpdb(TEXT)
    db.from_cache = from_cache
    return db


def _run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fresh: tlpdb.Tlpdb):
    stale = _db(from_cache=True)
    loads: list[bool] = []

    def resolver(console, refresh=False, prog=None):  # type: ignore[no-untyped-def]
        loads.append(refresh)
        return fresh if refresh else stale

    def install(index, *args, **kw):  # type: ignore[no-untyped-def]
        if index is stale:
            return archive.Result(
                installed=["tex"],
                downloaded=["tex"],
                failed=["texlive-scripts"],
                mismatched=["texlive-scripts"],
            )
        return archive.Result(
            installed=["texlive-scripts"], downloaded=["texlive-scripts"]
        )

    monkeypatch.setattr(env_setup, "_resolver_tlpdb", resolver)
    monkeypatch.setattr(archive, "install_packages", install)
    monkeypatch.setattr(lsr, "write_all", lambda targets: None)
    result = env_setup._archive_install(
        _Prog(),  # type: ignore[invalid-argument-type]
        None,
        tmp_path / ".texenv",
        standalone=True,
        roots=["scheme-minimal"],
        update=True,
    )
    return result, loads


def test_mismatch_with_a_cached_index_retries_with_a_new_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result, loads = _run(monkeypatch, tmp_path, _db(from_cache=False))
    assert loads == [False, True]
    assert result.failed == []
    assert result.installed == ["tex", "texlive-scripts"]
    assert result.downloaded == ["tex", "texlive-scripts"]


def test_no_retry_when_the_index_is_still_the_cached_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result, loads = _run(monkeypatch, tmp_path, _db(from_cache=True))
    assert loads == [False, True]
    assert result.failed == ["texlive-scripts"]
