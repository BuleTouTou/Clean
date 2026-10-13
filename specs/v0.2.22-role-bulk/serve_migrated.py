"""Consume a trusted, locally produced deployment snapshot exactly once."""
import sys; sys.path.insert(0, '/app')
import os,pickle
from pathlib import Path
from backend import core,mapping_jobs
from backend.app import app
import uvicorn
snapshot=Path('/release/tasks.pickle')
if snapshot.exists():
 assert snapshot.stat().st_uid==0 and snapshot.stat().st_mode & 0o077==0
 tasks=pickle.loads(snapshot.read_bytes())
 assert not core.TASKS
 for tid,task in tasks.items():
  assert tid==task['id']
  core.TASKS[tid]=task
  if task.get('estate_review_groups') is not None:mapping_jobs.submit(task,task['mapping']).result()
 os.replace(snapshot,snapshot.with_suffix('.loaded'))
uvicorn.run(app,host='0.0.0.0',port=8765,workers=1)
