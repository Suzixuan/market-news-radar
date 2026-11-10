"""R1 local snapshot exporter/foreground preview. Never starts acquisition or writes SQLite."""
from __future__ import annotations
import argparse
import asyncio
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import types
from datetime import datetime

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'backend'))
from app.api.editorial import create_preview_app, render_preview
from app.core.config import Settings, load_watchlist, load_relations
from app.services.editorial_translation import translate_editorial
from app.services.editorial import EditorialService
from app.models.news import NewsItem


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--snapshot',type=Path)
    parser.add_argument('--as-of')
    parser.add_argument('--output',type=Path)
    parser.add_argument('--serve-frozen',type=Path)
    parser.add_argument('--serve-live',type=Path,
                        help='Serve a read-only dynamic projection from the current SQLite repository')
    parser.add_argument('--compare-id')
    parser.add_argument('--baseline',default='84562899f83627f12943eaf1b85b0f1e8b8e7704')
    parser.add_argument('--serve',action='store_true')
    parser.add_argument('--port',type=int,default=8034)
    args=parser.parse_args()
    if args.serve_live:
        import uvicorn
        database=args.serve_live.resolve()
        if not database.is_file():
            raise SystemExit('Live repository does not exist')
        app=create_preview_app(database,config_dir=ROOT/'config')
        uvicorn.run(app,host='127.0.0.1',port=args.port)
        return
    if args.serve_frozen:
        import uvicorn
        folder=args.serve_frozen.resolve()
        manifest=json.loads((folder/'SHA256.json').read_text(encoding='utf-8'))
        payload_path=folder/'editorial.json'
        if hashlib.sha256(payload_path.read_bytes()).hexdigest()!=manifest['editorial.json']:
            raise SystemExit('Frozen projection checksum mismatch')
        payload=json.loads(payload_path.read_text(encoding='utf-8'))
        app=create_preview_app(ROOT/'data/market.db',payload['as_of'])
        app.state.editorial_payload=payload
        uvicorn.run(app,host='127.0.0.1',port=args.port)
        return
    if not args.snapshot or not args.as_of or not args.output:
        parser.error('--snapshot, --as-of and --output are required when exporting')
    if args.output.exists():
        raise SystemExit('Output already exists; frozen candidates must not be overwritten')
    watchlist=load_watchlist(ROOT/'config'); relations=load_relations(ROOT/'config')
    service=EditorialService(watchlist,relations)
    payload=service.read(args.snapshot.resolve(),datetime.fromisoformat(args.as_of))
    if args.compare_id:
        original=NewsItem.model_validate(payload['articles'][args.compare_id])
        code=subprocess.check_output(['git','show',f'{args.baseline}:backend/app/services/ticker_news_relevance.py'],cwd=ROOT).decode('utf-8')
        baseline=types.ModuleType('editorial_baseline');sys.modules[baseline.__name__]=baseline
        exec(compile(code,'baseline_ticker_news_relevance.py','exec'),baseline.__dict__)
        from dataclasses import asdict
        payload['counterexample']={'id':original.id,
            'before':asdict(baseline.TickerNewsRelevanceService(watchlist,relations).classify(original,'TSLA')),
            'after':asdict(service.relevance.classify(original,'TSLA')),
            'in_tsla_selection':any(original.id in s['article_ids'] and any(r['symbol']=='TSLA' for r in s['relations']) for s in payload['stories'])}
    payload = asyncio.run(translate_editorial(payload, Settings(), ROOT / ".run/editorial-r1/translation-cache.json"))
    args.output.mkdir(parents=True)
    (args.output/'editorial.json').write_text(json.dumps(payload,ensure_ascii=False,indent=2),encoding='utf-8')
    (args.output/'preview.html').write_text(render_preview(payload),encoding='utf-8')
    manifest={str(args.snapshot):hashlib.sha256(args.snapshot.read_bytes()).hexdigest()}
    for f in args.output.iterdir():
        manifest[f.name]=hashlib.sha256(f.read_bytes()).hexdigest()
    (args.output/'SHA256.json').write_text(json.dumps(manifest,indent=2),encoding='utf-8')
    (args.output/'VERSION.txt').write_text(f'{args.output.name}\nstatus=candidate\nparent=none (first editorial preview)\nas_of={args.as_of}\nbaseline={args.baseline}\nNo formal UI resources replaced.\n',encoding='utf-8')
    print(json.dumps(payload['counts']))
    print('Preview:',args.output/'preview.html')
    if args.serve:
        import uvicorn
        app=create_preview_app(args.snapshot.resolve(),args.as_of)
        app.state.editorial_payload=payload
        uvicorn.run(app,host='127.0.0.1',port=args.port)

if __name__=='__main__':
    main()
