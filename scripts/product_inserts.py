"""Compile proof-bound product inserts; timing for an editor, never final approval."""
import argparse
import hashlib
import json
import math
from pathlib import Path


def check(value, message):
    if not value:
        raise ValueError(message)


def digest(file):
    with file.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def inside(root, name):
    check(isinstance(name, str) and not Path(name).anchor and ':' not in name
          and '..' not in Path(name).parts and '\\' not in name, 'use project-relative paths')
    path = (root / name).resolve()
    check(path.is_relative_to(root), 'outside project')
    return path


def read(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def frames(value, fps):
    check(type(value) in (float, int) and math.isfinite(value) and value >= 0, 'invalid time')
    return round(value * fps)


def evidence(root, shot, version, fps, length):
    receipt = inside(root, shot['receipt'])
    data = read(receipt)
    check(receipt.name == 'capture.json' and data['schema'] == 'offline-demo/1'
          and data.get('status') == 'pending-review'
          and data['version'] == version and receipt.parent.name == data['key'],
          'wrong build or recording')
    file = inside(receipt.parent, data['file'])
    check(file.suffix == '.webm' and digest(file) == data['sha256'], 'changed recording')
    check('reviewedLead' in shot, 'review the recording lead against actual frames')
    lead = frames(shot['reviewedLead'], fps)
    trim = frames(shot.get('in', lead / fps), fps)
    stop = frames(shot.get('holdAt', length / fps), fps)
    check(0 < stop <= length and trim + stop <= frames(data['seconds'], fps),
          'shot exceeds recording')
    offset = lead - trim
    selected = []
    for name in shot['events']:
        matches = [e for e in data['events'] if e['id'] == name]
        check(len(matches) == 1, 'missing or ambiguous evidence')
        ev = matches[0]
        a, b, c = (offset + frames(ev[k], fps) for k in ('start', 'action', 'settled'))
        check(0 <= a <= b <= c < stop and (not selected or a >= selected[-1]['settled']),
              'cut or reordered action')
        check(ev['op'] == 'show' or (ev['op'] == 'click' and ev['result'].strip()
              and ev.get('feedback') and c + math.ceil(fps * .4) <= length),
              'missing or clipped feedback')
        selected.append(dict(ev, start=a, action=b, settled=c))
    check(any(e['op'] == 'click' for e in selected), 'need real interaction')
    return dict(media=file.relative_to(root).as_posix(), sha256=data['sha256'], trim=trim,
                receiptSha256=digest(receipt),
                viewport=data['viewport'], events=selected, holdAt=stop, disclosure='offline-demo')


def compile_plan(plan, root):
    fps = plan['fps']
    check(type(fps) is int and 12 <= fps <= 60 and plan['version'].strip(), 'invalid plan')
    cursor, shots, seen = 0, [], set()
    for shot in plan['shots']:
        name = shot['id']
        length = frames(shot['duration'], fps)
        check(name.strip() and name not in seen and shot['purpose'].strip() and length > 0,
              'missing purpose, duration or unique ID')
        seen.add(name)
        info = dict(id=name, kind=shot['kind'], purpose=shot['purpose'], frame=cursor, frames=length)
        if shot['kind'] == 'proof':
            info.update(evidence(root, shot, plan['version'], fps, length))
        else:
            check(shot['kind'] == 'illustration' and not {'receipt', 'media', 'events'} & shot.keys(),
                  'illustrations are not UI evidence')
            info.update(disclosure='illustration')
        shots.append(info)
        cursor += length
    check(any(s['kind'] == 'proof' for s in shots), 'missing product evidence')
    return dict(schema='product-inserts/1', status='pending-review', owner='editor', audio='mute',
                version=plan['version'], fps=fps, frames=cursor, shots=shots)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('plan', type=Path)
    parser.add_argument('out', type=Path)
    args = parser.parse_args()
    result = compile_plan(read(args.plan), args.plan.resolve().parent)
    with args.out.open('x', encoding='utf8') as output:
        json.dump(result, output, ensure_ascii=False, indent=2)
    print(result['status'], result['frames'], 'frames')
