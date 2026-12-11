"""deckanvil.fileio：存檔用唯一的暫存檔，同時存同一個檔案不會互相干擾。"""

import threading

from deckanvil.fileio import write_atomic


def test_write_atomic_text_bytes_and_no_leftovers(tmp_path):
    p = tmp_path / "sub" / "a.json"
    write_atomic(p, "一\n二\n")
    assert p.read_text(encoding="utf-8") == "一\n二\n"
    write_atomic(p, b"\x00\x01")
    assert p.read_bytes() == b"\x00\x01"
    assert [f.name for f in p.parent.iterdir()] == ["a.json"]


def test_write_atomic_concurrent_writers(tmp_path):
    # 以前固定用 a.tmp：兩個請求同時存檔會搶同一個暫存檔，Windows 上丟 WinError 32
    p = tmp_path / "a.json"
    errors = []

    def writer(n):
        try:
            for i in range(30):
                write_atomic(p, f"{n}-{i}")
        except OSError as e:
            errors.append(e)

    threads = [threading.Thread(target=writer, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert p.read_text(encoding="utf-8").endswith("-29")
    assert [f.name for f in tmp_path.iterdir()] == ["a.json"]
