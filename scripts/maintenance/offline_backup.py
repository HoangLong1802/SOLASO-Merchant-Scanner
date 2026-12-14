"""Offline, local-only copy for a fresh checkout at the same absolute path."""
import json
from pathlib import Path
from .cutover import ProjectPaths, maintenance_window, assert_idle, verified_copy, sha256

def selected(root):
    for p in root.iterdir():
        if p.name in {'data','exports','archive','recovery','output','results','sessions','checkpoints','queues'} or p.name.startswith('merchant_grid_'):
            yield p
        elif p.is_file() and (p.suffix.lower() in {'.csv','.xlsx','.xls','.db','.sqlite','.sqlite3'} or
                              p.name.startswith(('checkpoint','recovery','queue')) or p.name.endswith(('-wal','-journal'))):
            yield p

def files(p):
    if p.is_symlink() or p.is_junction():
        raise RuntimeError(f'Unexpected link: {p}')
    if p.is_dir():
        for child in p.iterdir():
            yield from files(child)
    elif not p.name.endswith(('.lock','-shm')):
        yield p

def snapshot(paths, dest):
    root=paths.root
    if dest.resolve().is_relative_to(root):
        raise ValueError('Choose a separate destination')
    with maintenance_window(paths):
        dest.mkdir(parents=True,exist_ok=False)
        hashes={}
        for entry in selected(root):
            for src in files(entry):
                rel=src.relative_to(root)
                target=dest/'payload'/rel
                target.parent.mkdir(parents=True,exist_ok=True)
                hashes[rel.as_posix()]=verified_copy(src,target)
        assert_idle(paths)
        if not hashes or {p.relative_to(root).as_posix():sha256(p) for e in selected(root) for p in files(e)}!=hashes:
            raise RuntimeError('Missing or changing data')
        assert_idle(paths)
        (dest/'manifest.json').write_text(json.dumps(hashes,indent=2),encoding='utf8')

def restore(paths, dest):
    hashes=json.loads((dest/'manifest.json').read_text(encoding='utf8'))
    payload=dest/'payload'
    with maintenance_window(paths):
        sources={p.relative_to(payload).as_posix():p for e in selected(payload) for p in files(e)}
        if not hashes or sources.keys()!=hashes.keys():
            raise ValueError('Unexpected backup contents')
        for rel,src in sources.items():
            if paths.inside(rel).exists() or sha256(src)!=hashes[rel]:
                raise ValueError(f'Existing file or invalid checksum: {rel}')
        for rel,src in sources.items():
            target=paths.inside(rel)
            target.parent.mkdir(parents=True,exist_ok=True)
            with target.open('xb') as out, src.open('rb') as inp:
                import shutil
                shutil.copyfileobj(inp,out)
            if sha256(target)!=hashes[rel]:
                raise ValueError(f'Failed verification: {rel}')
        assert_idle(paths)

if __name__=='__main__':
    import sys
    action={'save':snapshot,'restore':restore}[sys.argv[1]]
    action(ProjectPaths(Path(__file__).resolve().parents[2]),Path(sys.argv[2]))
