import importlib.util
import pathlib

spec = importlib.util.spec_from_file_location("trace_check", pathlib.Path("tools/trace_check.py"))
tc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tc)


def test_talep_ve_gereklilik_deseni():
    s = "CR-41: DAL seviyesine göre öğe filtresi [REQ-SW-007]"
    assert tc.TALEP.search(s).group(0) == "CR-41"
    assert tc.GEREK.search(s).group(1) == "REQ-SW-007"


def test_kuralsiz_mesaj():
    assert tc.TALEP.search("deneme: doğrudan push") is None
    assert tc.GEREK.search("deneme: doğrudan push") is None
