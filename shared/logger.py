import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
from config.settings import ROOT_DIR
LOG_DIR=ROOT_DIR/'logs'; LOG_DIR.mkdir(exist_ok=True)
logger=logging.getLogger('smarterp'); logger.setLevel(logging.INFO)
if not logger.handlers:
 h=RotatingFileHandler(LOG_DIR/'smarterp.log',maxBytes=2_000_000,backupCount=3,encoding='utf-8'); h.setFormatter(logging.Formatter('%(asctime)s | %(levelname)s | %(name)s | %(message)s')); logger.addHandler(h)
def audit_event(actor,department,tool,outcome,details=''):
 logger.info('actor=%s department=%s tool=%s outcome=%s details=%s',actor,department,tool,outcome,details)
