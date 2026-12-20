"""prep.py <content_dir> <ep> <work_dir> <openmontage_dir>
Builds public/<ep>/{media,voice,music}/ and public/<ep>/timeline.json from episodes/<ep>/:
  script.json (sections + narration text), shots.json (holds + moves), assets.json (sources), edit.json.
Narration: Piper (en_US-lessac-medium). Music: OpenMontage pixabay_music. Prints counts only (public logs)."""
import json, math, os, shutil, subprocess, sys
from concurrent.futures import ThreadPoolExecutor
C, EP, W, OM = sys.argv[1:5]
E = os.path.join(C, 'episodes', EP); P = os.path.join(C, 'public', EP)
REP = os.path.join(W, 'report'); SRC = os.path.join(W, 'src'); VD = os.path.join(W, 'voices')
for d in [REP, SRC, VD, P + '/media', P + '/voice', P + '/music']: os.makedirs(d, exist_ok=True)
FPS = 30; CW, CH = 2160, 3840            # 4K vertical master
def run(cmd, inp=None):
    r = subprocess.run(cmd, capture_output=True, input=inp)
    if r.returncode: raise RuntimeError(' '.join(map(str, cmd[:5])) + '\n' + r.stderr.decode(errors='replace')[-1200:])
    return r.stdout.decode(errors='replace')
def dur(f): return float(run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', f]).strip())
S = json.load(open(f'{E}/script.json', encoding='utf-8')); SH = json.load(open(f'{E}/shots.json'))['shots']
A = json.load(open(f'{E}/assets.json', encoding='utf-8')); ED = json.load(open(f'{E}/edit.json'))
warn = []
# ---- 1. narration (Piper) ----
vm = S['voice']['model']
run([sys.executable, '-m', 'piper.download_voices', '--download-dir', VD, vm])
vdur = {}
for i, s in enumerate(S['sections']):
    wav = f'{W}/{s["id"]}.wav'; mp3 = f'{P}/voice/{s["id"]}.mp3'
    run([sys.executable, '-m', 'piper', '-m', f'{VD}/{vm}.onnx', '--length-scale', str(S['voice'].get('length_scale', 1.0)), '-f', wav],
        inp=s['text'].encode())
    run(['ffmpeg', '-v', 'error', '-y', '-i', wav, '-af', 'apad=pad_dur=0.05', '-ar', '48000', '-ac', '2', '-c:a', 'libmp3lame', '-b:a', '192k', mp3])
    vdur[s['id']] = dur(mp3); os.remove(wav)
# ---- 2. timing ----
xf = ED.get('xfade_frames', 12)
sec_frames, t, starts = {}, 0, {}
for i, s in enumerate(S['sections']):
    lead = 15 if i == 0 else 6
    need = lead + math.ceil(vdur[s['id']] * FPS) + 14
    L = max(round(s['planned_seconds'] * FPS), need)
    starts[s['id']] = t; sec_frames[s['id']] = L; t += L
total = t
voice = [{'src': f'{EP}/voice/{s["id"]}.mp3', 'from': starts[s['id']] + (15 if i == 0 else 6)} for i, s in enumerate(S['sections'])]
eras = [{'from': starts[s['id']] + 4, 'dur': min(80, sec_frames[s['id']] - 8), 'date': s['date'], 'name': s['name']} for s in S['sections']]
shots = []
for s in S['sections']:
    mine = [x for x in SH if x['section'] == s['id']]; L = sec_frames[s['id']]; tot = sum(x['hold'] for x in mine); acc = 0
    for j, x in enumerate(mine):
        d = L - acc if j == len(mine) - 1 else round(x['hold'] / tot * L)
        shots.append({'id': x['id'], 'from': starts[s['id']] + acc, 'dur': d, 'move': x['move']}); acc += d
# ---- 3. media ----
from PIL import Image
Image.MAX_IMAGE_PIXELS = None
items = {a['name']: a for a in A['items']}
UA = A['user_agent']
def fetch(a):
    ext = os.path.splitext(a['url'].split('?')[0])[1].lower() or '.bin'; out = f'{SRC}/{a["name"]}{ext}'
    for k in range(5):
        r = subprocess.run(['curl', '-sSL', '--fail', '--retry', '3', '--retry-delay', '5', '-A', UA, '-o', out, a['url']], capture_output=True)
        if r.returncode == 0: return out
        subprocess.run(['sleep', str(8 * (k + 1))])
    raise RuntimeError(f'download failed: {a["name"]}')
need = {x['id']: (x['dur'] + xf) / FPS + 0.5 for x in shots}
def prepare(name):
    a = items[name]; f = fetch(a)
    if a['kind'] == 'film':
        out = f'{P}/media/{name}.mp4'
        run(['ffmpeg', '-v', 'error', '-y', '-stream_loop', '-1', '-i', f, '-t', f'{need[name]:.2f}', '-an',
             '-vf', f'scale={CW}:{CH}:force_original_aspect_ratio=increase:flags=lanczos,crop={CW}:{CH},fps={FPS},setsar=1,format=yuv420p',
             '-c:v', 'libx264', '-preset', 'medium', '-crf', '18', '-movflags', '+faststart', out])
        src_res = f'{a["w"]}x{a["h"]}'
    else:
        im = Image.open(f); im.load(); im = im.convert('RGB')
        w, h = im.size; k = max(CW * 1.12 / w, CH * 1.12 / h); k = min(k, 9000 / max(w, h) if max(w, h) * k > 9000 else k)
        if abs(k - 1) > 0.01: im = im.resize((max(1, round(w * k)), max(1, round(h * k))), Image.LANCZOS)
        out = f'{P}/media/{name}.jpg'; im.save(out, 'JPEG', quality=90, optimize=True)
        src_res = f'{w}x{h}'
        if k > 2.2: warn.append(f'{name}: upscaled {k:.1f}x')
    os.remove(f)
    return name, {'out': os.path.relpath(out, os.path.join(C, 'public')), 'src_res': src_res}
with ThreadPoolExecutor(4) as ex:
    media = dict(ex.map(prepare, [x['id'] for x in shots]))
for x in shots:
    x['src'] = media[x['id']]['out']; x['kind'] = 'vid' if items[x['id']]['kind'] == 'film' else 'img'
    if x['kind'] == 'vid': x['move'] = 'push'; x['push'] = 0.03
# ---- 4. music (OpenMontage pixabay_music) ----
sys.path.insert(0, OM)
music, mtrack = [], None
M = A['music']
if M.get('url'):
    try:
        src = f'{W}/music_dl' + os.path.splitext(M['url'].split('?')[0])[1]
        run(['curl', '-sSL', '--fail', '--retry', '4', '--retry-delay', '6', '-A', UA, '-o', src, M['url']])
        run(['ffmpeg', '-v', 'error', '-y', '-ss', str(M.get('start_seconds', 0)), '-i', src, '-ar', '48000', '-ac', '2', '-c:a', 'libmp3lame', '-b:a', '192k', f'{W}/music_src.mp3'])
        mtrack = {k: M.get(k) for k in ('title', 'artist', 'license', 'source')}
    except Exception as e:
        warn.append(f'music url failed: {str(e)[:200]}')
try:
    if mtrack: raise StopIteration
    from tools.audio.pixabay_music import PixabayMusic
    for q in [M['query']] + M.get('fallback_queries', []):
        r = PixabayMusic().execute({'query': q, 'min_duration': M['min_duration'], 'max_duration': M['max_duration'], 'output_path': f'{W}/music_src.mp3'})
        if r.success:
            mtrack = {'title': r.data.get('track_title'), 'artist': r.data.get('artist'), 'query': q, 'license': r.data.get('license')}; break
        warn.append(f'music query failed: {q}: {str(r.error)[:160]}')
except StopIteration:
    pass
except Exception as e:
    warn.append(f'music error: {str(e)[:300]}')
if mtrack:
    run(['ffmpeg', '-v', 'error', '-y', '-i', f'{W}/music_src.mp3', '-t', str(total / FPS + 2), '-ar', '48000', '-ac', '2', '-c:a', 'libmp3lame', '-b:a', '192k', f'{P}/music/bed.mp3'])
    mtrack['seconds'] = dur(f'{P}/music/bed.mp3')
    last = S['sections'][-1]['id']; vend = voice[-1]['from'] + math.ceil(vdur[last] * FPS)
    v, vc = ED.get('music_volume', 0.16), ED.get('music_volume_clear', 0.4)
    music = [{'src': f'{EP}/music/bed.mp3', 'from': 0, 'dur': total,
              'at': [0, 24, vend, vend + 20, total - 45, total], 'vol': [0, v, v, vc, vc, 0]}]
else:
    warn.append('NO MUSIC: brief requires a music bed')
et = ED.get('end_tag')
tl = {'fps': FPS, 'durationInFrames': total, 'xfade': xf, 'shots': shots, 'eras': eras, 'voice': voice, 'music': music,
      'endTag': {'text': et['text'], 'from': total - et['seconds'] * FPS, 'dur': et['seconds'] * FPS} if et else None}
json.dump(tl, open(f'{P}/timeline.json', 'w'))
shutil.copy(f'{P}/timeline.json', f'{REP}/timeline.json')
json.dump({'media': media, 'narration_seconds': vdur, 'music': mtrack, 'total_seconds': total / FPS}, open(f'{REP}/media.json', 'w'), indent=1)
# small proof sheet of every shot (for the owner only; locked)
proof = [Image.open(os.path.join(C, 'public', media[x['id']]['out'])).convert('RGB') if x['kind'] == 'img' else None for x in shots]
th = []
for x, im in zip(shots, proof):
    if im is None:
        fr = f'{W}/{x["id"]}_f.jpg'; run(['ffmpeg', '-v', 'error', '-y', '-ss', '1', '-i', os.path.join(C, 'public', x['src']), '-frames:v', '1', fr]); im = Image.open(fr)
    im = im.copy(); im.thumbnail((10000, 360)); w0 = im.size[0]; cx = max(0, (w0 - 203) // 2); th.append(im.crop((cx, 0, cx + 203, 360)))
sheet = Image.new('RGB', (203 * 9, 360 * math.ceil(len(th) / 9)), 'black')
for i, im in enumerate(th): sheet.paste(im, ((i % 9) * 203, (i // 9) * 360))
sheet.save(f'{REP}/proof.jpg', quality=85)
open(f'{REP}/warnings.txt', 'w').write('\n'.join(warn) + '\n')
shutil.rmtree(SRC, ignore_errors=True)
print(f'{len(shots)} shots, {len(S["sections"])} voice parts, music={"yes" if mtrack else "no"}, {total} frames ({total / FPS:.1f}s), {len(warn)} warnings')
