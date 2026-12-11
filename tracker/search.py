"""Iris job tracker: search over the index that build_index.py writes.

Recall first: every word must appear somewhere (company, title, link, note, description or Iris's history), any part of
a word matches ("found" finds "Foundry"), and words like "LLC" or "Inc" never rule a job out. When nothing matches,
close spellings are tried ("fondry" → "foundry"), then jobs matching only some of the words are shown, marked so.
"""
import difflib, json, re, sqlite3, time, unicodedata

OPTIONAL = set('llc inc corp co company ltd limited plc the of and for at a an in to on job jobs role position '
               'opening llp lp group'.split())
KIND_SCORE = {'logged': 0, 'history': -1, 'posting': -8}
STATUS_SCORE = {'applied': 3, 'needs_you': 2, 'failed': 1, 'skipped': 0, 'seen': 0}


def connect(path):
    db = sqlite3.connect('file:%s?mode=ro' % path, uri=True, check_same_thread=False)
    db.row_factory = sqlite3.Row
    db.create_function('wordin', 2, _word_in, deterministic=True)
    return db


def _word_in(term, text):
    return 1 if text and re.search(r'(?<![a-z0-9])' + re.escape(term), text.lower()) else 0


def parse(q):
    q = unicodedata.normalize('NFKC', q or '').strip().lower()
    phrases = [p.strip() for p in re.findall(r'"([^"]+)"', q) if p.strip()]
    rest = re.sub(r'"[^"]*"?', ' ', q)
    words = [w.strip(".,;:!?()[]{}'`") for w in re.split(r'[\s,;/|]+', rest)]
    words = [w for w in words if w]
    required = [w for w in words if w not in OPTIONAL]
    if not required and not phrases:
        required = words
    optional = [w for w in words if w not in required]
    return phrases, required, optional


def _fts_quote(t):
    return '"' + t.replace('"', '""') + '"'


def _like(t):
    return '%' + t.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%'


def _term_rids(db, term):
    """Rowids of jobs where the term appears in any field, description included."""
    rids = set()
    if len(term) >= 3:
        rids |= {r[0] for r in db.execute('select rowid from jobs_name where jobs_name match ?', (_fts_quote(term),))}
    else:
        rids |= {r[0] for r in db.execute(
            'select rid from jobs where wordin(?, company) or wordin(?, title) or wordin(?, note)', (term, term, term))}
    if re.fullmatch(r'[a-z0-9]+', term) and len(term) >= 2:
        try:
            rids |= {r[0] for r in db.execute('select rowid from jobs_desc where jobs_desc match ?', (_fts_quote(term) + '*',))}
        except sqlite3.OperationalError:
            pass
    else:
        rids |= {r[0] for r in db.execute("select rid from jobs where description like ? escape '\\'", (_like(term),))}
    return rids


_vocab_cache = {}


def _vocab(db, built_at):
    if _vocab_cache.get('at') != built_at:
        counts = {}
        for r in db.execute("select company, title from jobs where kind != 'posting'"):
            for w in re.findall(r'[a-z0-9+#]{3,}', ((r[0] or '') + ' ' + (r[1] or '')).lower()):
                counts[w] = counts.get(w, 0) + 1
        _vocab_cache.clear()
        _vocab_cache.update({'at': built_at, 'words': list(counts)})
    return _vocab_cache['words']


def _close(db, term, built_at):
    if len(term) < 4:
        return []
    return [w for w in difflib.get_close_matches(term, _vocab(db, built_at), n=4, cutoff=0.75) if w != term]


def _candidates(db, groups, mode='all'):
    """groups: one list of alternative terms per word. 'all' needs every word, 'any' needs one."""
    sets = []
    for alts in groups:
        s = set()
        for t in alts:
            s |= _term_rids(db, t)
        sets.append(s)
    if not sets:
        return set(), sets
    if mode == 'all':
        out = set(sets[0])
        for s in sets[1:]:
            out &= s
        return out, sets
    out = set()
    for s in sets:
        out |= s
    return out, sets


def _snippet(text, terms, width=110):
    if not text:
        return ''
    low = text.lower()
    hits = [low.find(t) for t in terms if t and low.find(t) >= 0]
    if not hits:
        return ''
    i = min(hits)
    a, b = max(0, i - width // 2), min(len(text), i + width)
    return ('…' if a else '') + re.sub(r'\s+', ' ', text[a:b]).strip() + ('…' if b < len(text) else '')


def _score(row, groups, whole, now, oldest):
    company, title = (row['company'] or '').lower(), (row['title'] or '').lower()
    url, note = (row['url'] or '').lower(), (row['note'] or '').lower()
    extra = (row['link_key'] or '').lower()
    desc = (row['description'] or '').lower()
    score, fields, matched = 0.0, set(), 0
    for alts in groups:
        best = 0
        for t in alts:
            s = 0
            if company == t or re.search(r'(?<![a-z0-9])' + re.escape(t) + r'(?![a-z0-9])', company):
                s, f = 30, 'company'
            elif t in company:
                s, f = 18, 'company'
            elif re.search(r'(?<![a-z0-9])' + re.escape(t), title):
                s, f = 12, 'title'
            elif t in title:
                s, f = 8, 'title'
            elif t in note:
                s, f = 4, 'note'
            elif t in url or t in extra:
                s, f = 3, 'link'
            elif t in desc:
                s, f = 1 + min(desc.count(t), 5) * 0.2, 'description'
            if s > best:
                best = s
                fields.add(f)
        score += best
        matched += 1 if best else 0
    if whole and len(whole) >= 3:
        if whole in company:
            score += 40
        elif whole in title:
            score += 20
        elif whole in (company + ' ' + title):
            score += 15
    score += KIND_SCORE.get(row['kind'], 0) + STATUS_SCORE.get(row['status'], 0)
    when = row['updated'] or row['at'] or 0
    if when and now > oldest:
        score += 4 * (when - oldest) / (now - oldest)
    return score, sorted(fields), matched


def _filters(f):
    where, args = [], []
    status = (f.get('status') or '').strip()
    if status == 'history':
        where.append("kind = 'history'")
    elif status == 'seen':
        where.append("kind = 'posting'")
    elif status:
        where.append('status = ?')
        args.append(status)
    if not f.get('postings') and status != 'seen':
        where.append("kind != 'posting'")
    if f.get('site'):
        where.append('site = ?')
        args.append(f['site'])
    if f.get('days'):
        try:
            where.append('coalesce(updated, at) >= ?')
            args.append(int(time.time() * 1000 - float(f['days']) * 86400000))
        except ValueError:
            pass
    return where, args


COLUMNS = ('rid, id, kind, company, title, status, at, updated, approx_time, url, site, note, link_key, '
           'description_source, description_count, steps, emails, resume')


def _brief(row, fields=(), terms=(), score=None):
    d = {k: row[k] for k in ('id', 'kind', 'company', 'title', 'status', 'at', 'updated', 'approx_time', 'url', 'site',
                             'description_source', 'steps', 'emails')}
    d['has_description'] = bool(row['description_source'])
    d['has_resume'] = bool(row['resume'])
    note = row['note'] or ''
    d['note'] = note.split(' | earlier')[0][:300]
    if terms and not ({'company', 'title'} & set(fields)):
        d['snippet'] = _snippet(note, terms) or _snippet(row['description'] or '', terms)
    d['matched'] = list(fields)
    if score is not None:
        d['score'] = round(score, 2)
    return d


def search(db, q, filters=None, limit=150):
    t0 = time.time()
    filters = filters or {}
    built_at = (db.execute("select v from meta where k = 'built_at'").fetchone() or [0])[0]
    phrases, required, optional = parse(q)
    where, args = _filters(filters)
    out = {'query': q, 'terms': phrases + required, 'optional': optional, 'corrected': {}, 'partial': False}

    if not phrases and not required:
        # no words: the newest jobs, for browsing
        rows = db.execute('select %s, description from jobs %s order by coalesce(updated, at) desc limit ?' % (
            COLUMNS, ('where ' + ' and '.join(where)) if where else ''), args + [limit]).fetchall()
        out.update(jobs=[_brief(r) for r in rows], total=len(rows), history=[], emails=[],
                   ms=int((time.time() - t0) * 1000))
        return out

    groups = [[p] for p in phrases] + [[t] for t in required]
    rids, sets = _candidates(db, groups)
    if not rids:
        # close spellings for the words that matched nothing
        fixed = False
        for i, (alts, s) in enumerate(zip(groups, sets)):
            if not s and i >= len(phrases):
                close = _close(db, alts[0], built_at)
                if close:
                    groups[i] = alts + close
                    out['corrected'][alts[0]] = close
                    fixed = True
        if fixed:
            rids, sets = _candidates(db, groups)
    if not rids and len(groups) > 1:
        rids, sets = _candidates(db, groups, 'any')
        out['partial'] = bool(rids)

    jobs = []
    if rids:
        rows = []
        ids = list(rids)
        for i in range(0, len(ids), 900):
            chunk = ids[i:i + 900]
            sql = 'select %s, description from jobs where rid in (%s)%s' % (
                COLUMNS, ','.join('?' * len(chunk)), (' and ' + ' and '.join(where)) if where else '')
            rows += db.execute(sql, chunk + args).fetchall()
        now = time.time() * 1000
        oldest = min([r['at'] or now for r in rows] or [now])
        whole = ' '.join(phrases + required)
        flat = [t for alts in groups for t in alts]
        scored = []
        for r in rows:
            s, fields, matched = _score(r, groups, whole, now, oldest)
            if out['partial']:
                s += 25 * matched
            scored.append((s, r, fields))
        scored.sort(key=lambda x: (-x[0], -(x[1]['updated'] or 0)))
        jobs = [_brief(r, f, flat, s) for s, r, f in scored[:limit]]
        out['total'] = len(scored)
    else:
        out['total'] = 0
    out['jobs'] = jobs
    flat = [t for alts in groups for t in alts]
    out['history'] = search_history(db, groups)
    out['emails'] = search_emails(db, flat)
    out['ms'] = int((time.time() - t0) * 1000)
    return out


def search_history(db, groups, limit=40):
    """Iris's steps that mention every word, grouped by session and page."""
    if not groups:
        return []
    cond, args = [], []
    for alts in groups:
        parts = []
        for t in alts:
            parts.append("(text like ? escape '\\' or title like ? escape '\\' or action like ? escape '\\')")
            args += [_like(t)] * 3
        cond.append('(' + ' or '.join(parts) + ')')
    rows = db.execute('select rid, session_id, pos, step, kind, url, title, text, action, link_key, job_id, at from steps '
                      'where %s order by session_id, pos limit 4000' % ' and '.join(cond), args).fetchall()
    found = {}
    for r in rows:
        key = (r['session_id'], r['link_key'] or re.sub(r'[?#].*', '', r['url'] or '') or r['kind'])
        g = found.get(key)
        if not g:
            g = found[key] = {'session_id': r['session_id'], 'url': r['url'], 'title': r['title'], 'job_id': r['job_id'],
                              'first_step': r['step'], 'last_step': r['step'], 'first_at': r['at'], 'last_at': r['at'],
                              'count': 0, 'samples': [], 'kind': r['kind']}
        g['count'] += 1
        g['last_step'], g['last_at'] = r['step'], r['at']
        g['job_id'] = g['job_id'] or r['job_id']
        if len(g['samples']) < 3:
            g['samples'].append({'step': r['step'], 'kind': r['kind'], 'text': (r['action'] or r['text'] or '')[:500]})
    groups_out = sorted(found.values(), key=lambda g: -(g['last_at'] or 0))
    if groups_out:
        titles = {}
        ids = [g['job_id'] for g in groups_out if g['job_id']]
        for i in range(0, len(ids), 900):
            for r in db.execute('select id, company, title, status, kind from jobs where id in (%s)' % ','.join('?' * len(ids[i:i + 900])), ids[i:i + 900]):
                titles[r['id']] = dict(r)
        for g in groups_out:
            g['job'] = titles.get(g['job_id'])
    return groups_out[:limit]


def search_emails(db, terms, limit=40):
    terms = [t for t in terms if len(t) >= 3]
    if not terms:
        return []
    try:
        if not db.execute('select 1 from emails limit 1').fetchone():
            return []
        rows = db.execute('select e.* from emails_fts f join emails e on e.rid = f.rowid where emails_fts match ? order by e.at desc limit ?',
                          (' AND '.join(_fts_quote(t) for t in terms), limit)).fetchall()
    except sqlite3.OperationalError:
        return []
    return [dict(r) for r in rows]


def job_detail(db, job_id):
    r = db.execute('select * from jobs where id = ?', (job_id,)).fetchone()
    if not r:
        return None
    d = dict(r)
    for k in ('urls', 'reqs', 'also_at'):
        try:
            d[k] = json.loads(d[k] or '[]')
        except ValueError:
            d[k] = []
    d.pop('rid', None)
    parts = (d.get('note') or '').split(' | earlier')
    d['notes'] = [p.strip(' :') for p in parts if p.strip(' :')]
    d['history'] = [dict(x) for x in db.execute(
        'select session_id, step, kind, url, title, text, action, at from steps where job_id = ? order by session_id, pos limit 400',
        (job_id,))]
    d['emails'] = [dict(x) for x in db.execute('select at, sender, subject, snippet, link from emails where job_id = ? order by at', (job_id,))]
    if d.get('company_key'):
        d['same_company'] = [dict(x) for x in db.execute(
            "select id, kind, company, title, status, at, updated, site from jobs where company_key = ? and id != ? and kind != 'posting' "
            'order by coalesce(updated, at) desc limit 50', (d['company_key'], job_id))]
    else:
        d['same_company'] = []
    return d


def status(db):
    meta = {r[0]: json.loads(r[1]) for r in db.execute('select k, v from meta')}
    meta['by_status'] = {r[0]: r[1] for r in db.execute("select status, count(*) from jobs where kind != 'posting' group by status")}
    meta['by_kind'] = {r[0]: r[1] for r in db.execute('select kind, count(*) from jobs group by kind')}
    meta['sites'] = [r[0] for r in db.execute("select site from jobs where kind != 'posting' and site != '' group by site "
                                              'order by count(*) desc limit 25')]
    return meta
