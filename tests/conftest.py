import hashlib
from pathlib import Path

import keyring
import pytest
from keyring.backend import KeyringBackend

from fourwalls import ledger, readers
from fourwalls.db import Store
from fourwalls.parse import parse, parse_deel

S = Path(__file__).parent.parent / "samples"
PASS = "correct horse's battery"


class MemoryKeyring(KeyringBackend):
    priority = 1
    def __init__(self): self.d = {}
    def get_password(self, s, u): return self.d.get((s, u))
    def set_password(self, s, u, p): self.d[(s, u)] = p
    def delete_password(self, s, u): self.d.pop((s, u), None)


@pytest.fixture(autouse=True)
def no_real_keychain():
    keyring.set_keyring(MemoryKeyring())


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "data")
    s.create(PASS)
    yield s
    s.close()


@pytest.fixture
def c(store):
    return store.c


def put(c, name, owner, pw=None):
    raw = (S / name).read_bytes()
    doc = readers.read(raw, name, pw)
    digest = hashlib.sha256(raw).hexdigest()
    if "deel" in name:
        return ledger.save_deel(c, parse_deel(doc), name, owner, digest)
    return ledger.save(c, parse(doc), owner, digest)


@pytest.fixture
def family(store):
    c = store.c
    rohan = ledger.add_entity(c, "MR ROHAN MEHTA", "person")
    kavya = ledger.add_entity(c, "KAVYA MEHTA", "person")
    biz = ledger.add_entity(c, "M/S. MEHTA DIGITAL SERVICES", "business", rohan)
    huf = ledger.add_entity(c, "ROHAN MEHTA HUF", "huf")
    for name, who, pw in [("01_hdfc_savings.pdf", rohan, None), ("02_hdfc_current.xlsx", biz, None), ("03_hdfc_credit_card.pdf", rohan, None),
                          ("04_kotak_savings.csv", kavya, None), ("05_kotak_credit_card.pdf", kavya, None), ("06_sbi_savings.xls", rohan, None),
                          ("07_sbi_credit_card.pdf", kavya, "sample123"), ("08_icici_current.xlsx", biz, None), ("09_bob_onecard.pdf", rohan, None),
                          ("10_scapia_visa_rupay.pdf", rohan, None), ("11_deel_transactions.csv", rohan, None), ("14_icici_huf_savings.pdf", huf, None)]:
        put(c, name, who, pw)
    store.ids = dict(rohan=rohan, kavya=kavya, biz=biz, huf=huf)
    return store
