"""Central, lock-protected CSV data access for the SmartERP shared dataset."""
from pathlib import Path
import csv, os, tempfile, threading
from config.settings import DATASET_DIR
_LOCK = threading.RLock()
class CSVDatabase:
    def __init__(self, data_dir: Path = DATASET_DIR): self.data_dir=Path(data_dir); self.data_dir.mkdir(parents=True,exist_ok=True)
    def path(self, table: str) -> Path:
        name=Path(table).name; name=name if name.endswith('.csv') else name+'.csv'; return self.data_dir/name
    def read(self, table: str) -> list[dict]:
        p=self.path(table)
        if not p.exists(): raise FileNotFoundError(f"Dataset table not found: {p.name}")
        with _LOCK, p.open(newline='',encoding='utf-8-sig') as f: return list(csv.DictReader(f))
    def write(self, table: str, rows: list[dict], columns: list[str] | None=None) -> None:
        p=self.path(table); p.parent.mkdir(parents=True,exist_ok=True)
        with _LOCK:
            if columns is None:
                if p.exists():
                    with p.open(newline='',encoding='utf-8-sig') as f: columns=next(csv.reader(f),[])
                elif rows: columns=list(rows[0])
                else: raise ValueError('columns required when creating an empty table')
            fd,tmp=tempfile.mkstemp(dir=p.parent,prefix=p.stem+'_',suffix='.tmp',text=True)
            try:
                with os.fdopen(fd,'w',newline='',encoding='utf-8') as f:
                    w=csv.DictWriter(f,fieldnames=columns,extrasaction='ignore'); w.writeheader(); w.writerows(rows); f.flush(); os.fsync(f.fileno())
                os.replace(tmp,p)
            finally:
                if os.path.exists(tmp): os.unlink(tmp)
    def append(self, table: str, row: dict) -> None: self.write(table,self.read(table)+[row])
    def exists(self, table: str) -> bool: return self.path(table).is_file()
db=CSVDatabase()
