"""Controller regression for append-only publication: synthetic temporary data only."""
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

folder=Path(sys.argv[1]).resolve()
sys.path.insert(0,str(folder))
import phase3_pipeline as pipeline

with tempfile.TemporaryDirectory(dir=folder) as name:
    root=Path(name)
    entry=root/'example.json'
    saved=b'{"writer":"first"}\n'
    second=b'{"writer":"second"}\n'
    original_fsync=pipeline.os.fsync
    def finish_other_writer(fd):
        original_fsync(fd)
        if not entry.exists():
            with entry.open('xb') as out:
                out.write(saved)
    with patch.object(pipeline.os,'fsync',side_effect=finish_other_writer):
        try:
            pipeline.publish_registry_entry(entry,second)
        except (FileExistsError,pipeline.PipelineError):
            pass
    assert entry.read_bytes()==saved,'A completed existing registry entry was replaced'
