"""wk import (docs/FORMAT.md 15.10): CSV and Markdown tables, idempotent re-runs, dry run, refusals."""
from worktrack.store import Store


def _rows():
    return Store.discover().all_rows()


def _write(tmp_path, name, text):
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return str(p)


CSV = "Name,Score,Mode,Note\nFirst item,3,explore,alpha\nSecond item,5,exploit,beta\n"


def test_csv_import_creates_items_with_source(repo, wk, tmp_path):
    path = _write(tmp_path, "ideas.csv", CSV)
    code, data = wk.j("import", path, "--map", "Name=title,Score=value,Mode=mode,Note=section:Caveats")
    assert code == 0, data
    assert [r["status"] for r in data["rows"]] == ["new", "new"]
    assert data["new"] == 2 and data["skip"] == 0
    rows = _rows()
    sources = sorted(r["source"] for r in rows.values())
    assert sources == ["ideas.csv#1", "ideas.csv#2"]
    by_title = {r["title"]: r for r in rows.values()}
    assert by_title["First item"]["state"] == "option"  # default state
    assert by_title["First item"]["kind"] == "work"
    assert by_title["First item"]["value"] == "3"
    assert by_title["First item"]["mode"] == "explore"


def test_csv_text_output_lines(repo, wk, tmp_path):
    path = _write(tmp_path, "ideas.csv", CSV)
    r = wk("import", path, "--map", "Name=title")
    assert r.code == 0, r
    lines = r.out.strip().splitlines()
    assert lines[0].startswith("new tp-") and lines[0].endswith("ideas.csv#1 First item")
    assert lines[1].split()[1].startswith("tp-")
    assert lines[1].endswith("ideas.csv#2 Second item")


def test_markdown_first_table_and_escaped_pipe(repo, wk, tmp_path):
    md = (
        "# Notes\n\nsome text\n\n"
        "| Title | Summary |\n"
        "|---|:---:|\n"
        "| Pipe \\| inside | plain |\n"
        "|  Padded  | x \\| y |\n"
        "\n"
        "| Other | table |\n"
        "|---|---|\n"
        "| not | imported |\n"
    )
    path = _write(tmp_path, "plan.md", md)
    code, data = wk.j("import", path, "--map", "Title=title,Summary=summary")
    assert code == 0, data
    assert data["new"] == 2
    rows = {r["source"]: r for r in _rows().values()}
    assert rows["plan.md#1"]["title"] == "Pipe | inside"
    assert rows["plan.md#2"]["title"] == "Padded"
    shown = wk("show", rows["plan.md#2"]["id"], "-l", "2").out
    assert "x | y" in shown  # the escaped pipe is a literal pipe in the summary too
    assert not any(r["title"] == "not" for r in _rows().values())


def test_rerun_is_idempotent(repo, wk, tmp_path):
    path = _write(tmp_path, "ideas.csv", CSV)
    assert wk.j("import", path, "--map", "Name=title")[0] == 0
    before = set(_rows())
    code, data = wk.j("import", path, "--map", "Name=title")
    assert code == 0, data
    assert [r["status"] for r in data["rows"]] == ["skip", "skip"]
    assert data["new"] == 0 and data["skip"] == 2
    assert set(_rows()) == before


def test_dry_run_writes_nothing(repo, wk, tmp_path):
    path = _write(tmp_path, "ideas.csv", CSV)
    r = wk("import", path, "--map", "Name=title", "--dry-run")
    assert r.code == 0, r
    assert r.out.strip().splitlines() == [
        "new ideas.csv#1 First item",
        "new ideas.csv#2 Second item",
    ]
    assert _rows() == {}
    assert wk.j("import", path, "--map", "Name=title", "--dry-run")[1]["dry_run"] is True
    # after a real import the dry run reports skip and still writes nothing
    assert wk.j("import", path, "--map", "Name=title")[0] == 0
    n = len(_rows())
    r = wk("import", path, "--map", "Name=title", "--dry-run")
    assert r.out.strip().splitlines() == ["skip ideas.csv#1 First item", "skip ideas.csv#2 Second item"]
    assert len(_rows()) == n


def test_bad_score_refuses_whole_import(repo, wk, tmp_path):
    path = _write(tmp_path, "bad.csv", "Name,Value\nok,2\nbad,7\n")
    r = wk("import", path, "--map", "Name=title,Value=value")
    assert r.code == 5, r
    assert "row 2" in r.err
    assert _rows() == {}


def test_bad_mode_and_non_integer_score_refused(repo, wk, tmp_path):
    path = _write(tmp_path, "bad2.csv", "Name,Cost\none,x\n")
    r = wk("import", path, "--map", "Name=title,Cost=cost")
    assert r.code == 5 and "row 1" in r.err, r
    path = _write(tmp_path, "bad3.csv", "Name,Mode\none,sprint\n")
    r = wk("import", path, "--map", "Name=title,Mode=mode")
    assert r.code == 5 and "explore or exploit" in r.err, r
    assert _rows() == {}


def test_section_mapping_allowed_and_refused(repo, wk, tmp_path):
    path = _write(tmp_path, "sec.csv", "Name,Caveat,Abs\none,watch the sensor,nope\n")
    r = wk("import", path, "--map", "Name=title,Caveat=section:Caveats")
    assert r.code == 0, r
    (row,) = _rows().values()
    cid = row["id"]
    shown = wk("show", cid, "-l", "2")
    assert "watch the sensor" in shown.out
    # Abstract is a section of kind idea only: refused for a work item
    r = wk("import", path, "--map", "Name=title,Abs=section:Abstract")
    assert r.code == 5, r
    assert "Abstract" in r.err
    # the same file with kind idea accepts it
    path2 = _write(tmp_path, "sec2.csv", "Name,Abs\ntwo,an abstract\n")
    r = wk("import", path2, "--map", "Name=title,Abs=section:Abstract", "--kind", "idea")
    assert r.code == 0, r


def test_bad_map_and_missing_title_refused(repo, wk, tmp_path):
    path = _write(tmp_path, "m.csv", "Name,Other\na,b\n")
    assert wk("import", path, "--map", "Name=summary").code == 2
    assert wk("import", path, "--map", "Nope=title").code == 2
    assert wk("import", path, "--map", "Name=bogus").code == 2
    assert wk("import", path, "--map", "Other=title").code == 0  # any column may be the title


def test_row_without_title_refused(repo, wk, tmp_path):
    path = _write(tmp_path, "t.csv", "Name,Other\n,b\n")
    r = wk("import", path, "--map", "Name=title")
    assert r.code == 5 and "row 1" in r.err, r
    assert _rows() == {}


def test_evidence_kind_imports_records_idempotently(repo, wk, tmp_path):
    path = _write(tmp_path, "e.csv", "Name,Kind,T,M\nmeasure one,evidence,project,p50=5us\n")
    code, d = wk.j("import", path, "--map", "Name=title,Kind=kind,T=targets,M=metrics")
    assert code == 0, d
    recs = list((wk.store / "evidence").rglob("*.md"))
    assert recs and "measure one" in recs[0].read_text() and "source: e.csv#1" in recs[0].read_text()
    assert wk.j("import", path, "--map", "Name=title,Kind=kind,T=targets,M=metrics")[1]["new"] == 0


def test_group_option_places_items(repo, wk, tmp_path):
    path = _write(tmp_path, "g.csv", "Name\none\n")
    assert wk.j("import", path, "--map", "Name=title", "--group", "lab/perf")[0] == 0
    (row,) = _rows().values()
    assert row["group"] == "groups/lab/perf"


def test_show_map_fields_lists_per_kind(repo, wk):
    code, data = wk.j("import", "--show-map-fields")
    assert code == 0 and "work" in data and "title" in data["work"]["fields"]
    assert "Summary" in data["work"]["sections"]
    code, one = wk.j("import", "--show-map-fields", "--kind", "work")
    assert code == 0 and "work" in one and "register" not in one and len([k for k in one if k != "ok"]) == 1
    assert wk("import", "--show-map-fields", "--kind", "nope").code != 0
    r = wk("import", "--show-map-fields")
    assert r.code == 0 and "fields:" in r.out


def test_import_help_epilog_lists_fields(repo, wk):
    r = wk.run("import", "--help")
    assert "Allowed --map fields" in r.out and "section:<Name>" in r.out


def test_map_names_are_case_insensitive(repo, wk, tmp_path):
    path = _write(tmp_path, "c.csv", CSV)
    code, data = wk.j("import", path, "--map", " name = TITLE , score=Value, Note=Section:summary")
    assert code == 0, data
    rows = {r["title"]: r for r in _rows().values()}
    assert rows["First item"]["value"] == "3"


def test_unknown_field_error_lists_allowed(repo, wk, tmp_path):
    path = _write(tmp_path, "c.csv", CSV)
    r = wk("import", path, "--map", "Name=title,Note=colour")
    assert r.code != 0
    assert "Note" in r.err and "colour" in r.err and "allowed fields:" in r.err and "--show-map-fields" in r.err


def test_bad_section_error_lists_allowed(repo, wk, tmp_path):
    path = _write(tmp_path, "c.csv", CSV)
    r = wk("import", path, "--map", "Name=title,Note=section:Nonsense")
    assert r.code != 0
    assert "kind work" in r.err and "sections" in r.err and "Summary" in r.err
