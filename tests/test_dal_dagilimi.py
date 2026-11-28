from ksa.kayit import rapor


def test_dal_dagilimi():
    k = [{"tur": "yazilim", "dal": "A"}, {"tur": "yazilim", "dal": "C"}, {"tur": "donanim", "dal": "A"}]
    assert rapor(k)["dallar"] == {"A": 2, "C": 1}
