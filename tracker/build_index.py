#!/usr/bin/env python3
"""Iris job tracker: builds the search index.

It reads what Iris has already saved and never writes to Iris's files:
  iris-applications.json   every job Iris logged (applied, skipped, needs you, failed)
  iris-sessions/*.json     every step Iris took: the page, its title, Iris's thought, the actions it logged
  iris-postings.jsonl      the job descriptions Iris read
  <resumes>/*/jd.txt       the descriptions the resume tool saved, one folder per tailored resume
  emails.jsonl (optional)  emails to search too, one JSON object per line: at, from, subject, snippet, link
Jobs that Iris logged in a step, or confirmed on a page, but that never reached its applications log are added
as "history" jobs, so a search does not miss them.

The index is a single SQLite file. It is built under a temporary name and renamed at the end, so a search running
at the same time keeps reading the old one.

    python3 build_index.py [--out index.db] [--iris DIR] [--resumes DIR] [--extra postings.jsonl ...] [--emails FILE]
"""
import argparse, glob, json, os, re, sqlite3, sys, time, urllib.parse

# ---------------------------------------------------------------- places


def default_iris_dir():
    if os.environ.get('IRIS_DATA_DIR'):
        return os.path.expanduser(os.environ['IRIS_DATA_DIR'])
    home = os.path.expanduser('~')
    if sys.platform == 'darwin':
        return os.path.join(home, 'Library', 'Application Support', 'Iris')
    if os.name == 'nt':
        return os.path.join(os.environ.get('APPDATA', home), 'Iris')
    return os.path.join(os.environ.get('XDG_CONFIG_HOME', os.path.join(home, '.config')), 'Iris')


def default_cache_dir():
    if os.environ.get('IRIS_TRACKER_DIR'):
        return os.path.expanduser(os.environ['IRIS_TRACKER_DIR'])
    home = os.path.expanduser('~')
    if sys.platform == 'darwin':
        return os.path.join(home, 'Library', 'Caches', 'Iris Tracker')
    return os.path.join(os.environ.get('XDG_CACHE_HOME', os.path.join(home, '.cache')), 'iris-tracker')


def default_resumes_dir():
    return os.path.expanduser(os.environ.get('IRIS_RESUMES_DIR') or os.path.join('~', 'Documents', 'Iris Resumes'))


def default_extra():
    return [os.path.expanduser(p) for p in (os.environ.get('IRIS_TRACKER_EXTRA') or '').split(os.pathsep) if p.strip()]


def default_emails():
    return os.path.expanduser(os.environ.get('IRIS_TRACKER_EMAILS') or os.path.join(default_cache_dir(), 'emails.jsonl'))


# ---------------------------------------------------------------- keys

SUFFIX = re.compile(r'\b(llc|l\.l\.c|inc|incorporated|corp|corporation|co|company|ltd|limited|plc|llp|lp|gmbh|pllc|the)\b\.?', re.I)
GENERIC_PATHS = {'', '/', '/jobs', '/careers', '/search', '/job-search', '/jobs/search', '/en-us', '/en', '/home', '/apply',
                 '/candidate', '/dashboard', '/explore', '/feed', '/login', '/signin', '/sign-in', '/register', '/myjobs'}
ID_PARAMS = ('jk', 'vjk', 'gh_jid', 'currentjobid', 'jobid', 'job_id', 'jobreqid', 'requisitionid', 'reqid', 'postingid',
             'ashby_jid', 'token')
TAIL = re.compile(r'(/(apply|application|applymanually|autofillwithresume|login|signin|register|thank-?you|confirmation|'
                  r'submitted|review|questions|resume|step-?\d+|details|description))+$')


def squash(s):
    return re.sub(r'[^a-z0-9]+', '', (s or '').lower())


def company_key(company):
    return squash(SUFFIX.sub(' ', company or ''))


def name_key(company, title):
    c, t = company_key(company), squash(title)
    return c + '|' + t if c and t else ''


def link_key(url):
    """The part of a job link that names the posting, or None for pages that are not one job (searches, inboxes)."""
    if not url or not isinstance(url, str):
        return None
    try:
        u = urllib.parse.urlsplit(url.strip())
        q = {k.lower(): v[0] for k, v in urllib.parse.parse_qs(u.query).items() if v and v[0]}
    except ValueError:
        return None
    host = (u.hostname or '').lower()
    if host.startswith('www.'):
        host = host[4:]
    path = urllib.parse.unquote(u.path or '').lower().rstrip('/')
    if not host or host.endswith('google.com') or host.endswith('gmail.com'):
        return None
    if host.endswith('joinhandshake.com'):
        m = re.search(r'/(?:job-search|jobs|stu/jobs|postings)/(\d+)', path)
        return 'handshake/' + m.group(1) if m else None
    if host.endswith('indeed.com'):
        k = q.get('jk') or q.get('vjk')
        return 'indeed/' + k.lower() if k else None
    if host.endswith('linkedin.com'):
        m = re.search(r'/jobs/view/(?:[^/]*?-)?(\d{6,})', path)
        k = m.group(1) if m else q.get('currentjobid')
        return 'linkedin/' + k if k else None
    if 'greenhouse.io' in host or q.get('gh_jid'):
        m = re.search(r'/jobs/(\d+)', path)
        k = q.get('gh_jid') or (m.group(1) if m else None) or (q.get('token') if 'greenhouse.io' in host else None)
        return 'greenhouse/' + k if k else None
    if host == 'jobs.lever.co':
        parts = path.strip('/').split('/')
        return 'lever/' + parts[1] if len(parts) > 1 else None
    if host == 'jobs.ashbyhq.com':
        m = re.search(r'/([0-9a-f]{8}-[0-9a-f-]{27,})', path)
        return 'ashby/' + m.group(1) if m else None
    if 'myworkdayjobs.com' in host or 'myworkdaysite.com' in host:
        m = re.search(r'/job/(?:[^/]+/)*?[^/]*_([a-z0-9-]+)(?:/|$)', path)
        return 'workday/' + host.split('.')[0] + '/' + m.group(1) if m else None
    path = TAIL.sub('', path)
    keep = sorted(k + '=' + q[k].lower() for k in ID_PARAMS if k in q)
    if path in GENERIC_PATHS and not keep:
        return None
    return host + path + ('?' + '&'.join(keep) if keep else '')


def site_of(url):
    try:
        host = (urllib.parse.urlsplit(url or '').hostname or '').lower()
    except ValueError:
        return ''
    for word, name in (('joinhandshake', 'Handshake'), ('indeed', 'Indeed'), ('linkedin', 'LinkedIn'),
                       ('greenhouse', 'Greenhouse'), ('lever.co', 'Lever'), ('workday', 'Workday'), ('ashbyhq', 'Ashby'),
                       ('icims', 'iCIMS'), ('oraclecloud', 'Oracle'), ('smartrecruiters', 'SmartRecruiters'),
                       ('taleo', 'Taleo'), ('successfactors', 'SuccessFactors'), ('jobvite', 'Jobvite'), ('bamboohr', 'BambooHR'),
                       ('workable', 'Workable'), ('ultipro', 'UKG'), ('ukg', 'UKG'), ('dice.com', 'Dice'), ('adp', 'ADP'),
                       ('paylocity', 'Paylocity'), ('rippling', 'Rippling')):
        if word in host:
            return name
    host = host[4:] if host.startswith('www.') else host
    return host


# ---------------------------------------------------------------- reading


def read_json(path, *fallbacks, tries=3):
    # Iris rewrites these files while it runs; a half-written file is read again, then its backup is used
    for p in (path,) + fallbacks:
        for _ in range(tries):
            try:
                with open(p, encoding='utf-8', errors='replace') as f:
                    return json.load(f)
            except FileNotFoundError:
                break
            except ValueError:
                time.sleep(0.3)
    return None


def read_jsonl(path):
    if not path or not os.path.exists(path):
        return
    with open(path, encoding='utf-8', errors='replace') as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except ValueError:
                continue  # a line cut short while it was written


def ms(value):
    """Milliseconds from a number (ms or s) or an ISO date; None when unknown."""
    if value is None or value == '':
        return None
    if isinstance(value, (int, float)):
        return int(value if value > 1e11 else value * 1000)
    try:
        from datetime import datetime
        s = str(value).strip().replace('Z', '+00:00')
        return int(datetime.fromisoformat(s).timestamp() * 1000)
    except ValueError:
        return None


CONFIDENCE = re.compile(r'^\s*\((?:high|medium|low)\)\s*', re.I)
CONFIRMED = re.compile(r"confirmed applied|application (?:was |has been |is )?(?:submitted|sent|received|complete)|"
                       r"applied on [a-z]+ \d|submitted successfully|thank you for applying|your application has been sent|"
                       r"'withdraw application'|withdraw application' button|application submitted!", re.I)
NOT_CONFIRMED = re.compile(r'stale|not (?:yet )?(?:submitted|confirmed)|no confirmation|didn.t go through|failed|'
                           r'already (?:applied|submitted|logged)|previously applied|\b(?:is|was|been) logged\b|logged (?:it|as|applied)', re.I)
JOB_WORD = re.compile(r'(?i)\b(developer|engineer|engineering|analyst|scientist|manager|intern|internship|architect|specialist|'
                      r'administrator|designer|consultant|associate|programmer|technician|tester|qa|devops|sre|researcher|lead|'
                      r'coordinator|director|officer|fellow|trainee|apprentice)s?\b')
NOT_A_NAME = re.compile(r'(?i)^(the|this|that|i|it|now|page|button|form|application|next|new|clicking|scroll|a|an|my|our|'
                        r'quick|submit|plan|step|both|two|three|all)\b')


def clean_thought(text):
    return CONFIDENCE.sub('', text or '').strip()


STOP = set('the and for with this that from have will into your about after before then than they them there their '
           'page button form click clicked application applied apply submit submitted logged next job jobs role'.split())


def words(text):
    return [w for w in re.findall(r'[a-z0-9+#]{3,}', (text or '').lower()) if w not in STOP]


NAME_PATTERNS = [
    # "… confirm Acme Foundry Java API Developer was submitted"
    re.compile(r"confirm(?:s|ed)?(?: that)?(?: the)? ([A-Z0-9][^.;:!?']{3,90}?) (?:was|is|has been) (?:submitted|sent|applied)"),
    # "Acme Foundry Java API Developer is full-time, …", "Globex Applied Data Scientist, Austin TX, full-time"
    re.compile(r"^([A-Z0-9][^.;:!?']{3,90}?)(?:,| is\b| was\b| has\b| confirmed\b| quick apply\b| posting\b)"),
]


def guess_name(thoughts):
    """A job's name from what Iris wrote about it; only a phrase that names a role ("… Developer") counts."""
    for t in thoughts:
        t = re.sub(r'^plan check:[^.]*?(?:;[^.;]*)*\.\s*', '', clean_thought(t), flags=re.I)
        for sentence in re.split(r'(?<=[.!?])\s+', t):
            for rx in NAME_PATTERNS:
                m = rx.search(sentence.strip())
                name = m.group(1).strip(' ,.') if m else ''
                if name and JOB_WORD.search(name) and not NOT_A_NAME.match(name) and len(name.split()) <= 12:
                    return name
    return ''


# ---------------------------------------------------------------- schema

SCHEMA = '''
create table meta (k text primary key, v text);
create table jobs (
  rid integer primary key, id text unique, kind text, company text, title text, status text,
  at integer, updated integer, approx_time integer default 0,
  url text, urls text, site text, note text, resume text, session_id text, reqs text, also_at text,
  link_key text, name_key text, company_key text,
  description text, description_url text, description_source text, description_count integer default 0,
  steps integer default 0, emails integer default 0);
create table sessions (id text primary key, title text, created integer, updated integer, steps integer);
create table steps (rid integer primary key, session_id text, pos integer, step integer, run text, kind text,
  url text, title text, text text, action text, link_key text, job_id text, at integer);
create index steps_job on steps(job_id);
create index steps_session on steps(session_id, pos);
create table emails (rid integer primary key, id text, at integer, sender text, subject text, snippet text, link text,
  company text, job_id text);
create virtual table jobs_name using fts5(company, title, url, note, extra, tokenize='trigram');
create virtual table jobs_desc using fts5(description, tokenize='porter unicode61 remove_diacritics 2');
create virtual table emails_fts using fts5(sender, subject, snippet, content='emails', content_rowid='rid', tokenize='trigram');
'''

# ---------------------------------------------------------------- build


class Builder:
    def __init__(self, iris, resumes, extra, emails, log=print):
        self.iris, self.resumes, self.extra, self.emails_path, self.log = iris, resumes, extra, emails, log
        self.jobs = {}          # id → job dict
        self.by_link = {}       # link key → [job id]
        self.by_name = {}       # name key → [job id]
        self.counts = {}

    # -- applications log
    def load_applications(self):
        data = read_json(os.path.join(self.iris, 'iris-applications.json'), os.path.join(self.iris, 'iris-applications.bak.json'))
        items = (data or {}).get('items') or []
        for i in items:
            if not isinstance(i, dict) or not i.get('id'):
                continue
            urls = [u for u in [i.get('url')] + list(i.get('urls') or []) + list(i.get('alsoAt') or []) if isinstance(u, str) and u]
            job = {'id': i['id'], 'kind': 'logged', 'company': i.get('company') or '', 'title': i.get('title') or '',
                   'status': i.get('status') or '', 'at': ms(i.get('at')), 'updated': ms(i.get('updated') or i.get('at')),
                   'url': i.get('url') or '', 'urls': urls, 'note': i.get('note') or '', 'resume': i.get('resume') or '',
                   'session_id': i.get('sessionId') or '', 'reqs': [str(r) for r in (i.get('requisitionIds') or [])],
                   'also_at': list(i.get('alsoAt') or [])}
            self.add_job(job)
        self.counts['logged'] = len(self.jobs)

    def add_job(self, job):
        job['link_keys'] = sorted({k for k in (link_key(u) for u in job.get('urls') or [job.get('url')]) if k})
        job['name_key'] = name_key(job['company'], job['title'])
        job['company_key'] = company_key(job['company'])
        self.jobs[job['id']] = job
        for k in job['link_keys']:
            self.by_link.setdefault(k, []).append(job['id'])
        if job['name_key']:
            self.by_name.setdefault(job['name_key'], []).append(job['id'])

    def drop_generic_links(self):
        # a link shared by many different jobs is a search or form page, not one posting: never match on it
        for k, ids in list(self.by_link.items()):
            if len({self.jobs[i]['name_key'] or i for i in ids}) > 3:
                del self.by_link[k]
                for i in ids:
                    self.jobs[i]['link_keys'] = [x for x in self.jobs[i]['link_keys'] if x != k]

    def find_job(self, link_keys=(), nkey='', session_id=''):
        ids = []
        for k in link_keys:
            ids += self.by_link.get(k, [])
        if not ids and nkey:
            ids = self.by_name.get(nkey, [])
        if not ids:
            return None
        same = [i for i in ids if session_id and self.jobs[i].get('session_id') == session_id]
        pick = same or ids
        return max(pick, key=lambda i: self.jobs[i].get('updated') or 0)

    # -- sessions (Iris's history)
    def load_sessions(self, db):
        files = sorted(glob.glob(os.path.join(self.iris, 'iris-sessions', '*.json')), key=os.path.getmtime)
        step_rows, unlogged, groups = [], {}, {}
        for path in files:
            d = read_json(path)
            if not isinstance(d, dict):
                continue
            sid = d.get('id') or os.path.basename(path)[:-5]
            items = d.get('items') or []
            created, updated = ms(d.get('created')), ms(d.get('updated'))
            anchors = []
            rows = []
            last_step = 0
            for pos, x in enumerate(items):
                if not isinstance(x, dict):
                    continue
                kind = x.get('kind')
                if kind == 'step':
                    try:
                        last_step = int(x.get('step') or last_step)
                    except (TypeError, ValueError):
                        pass
                    acts = x.get('actions') or []
                    act_txt = []
                    url = x.get('url') or ''
                    job_id = None
                    for a in acts if isinstance(acts, list) else []:
                        if not isinstance(a, dict):
                            continue
                        if a.get('type') == 'log_application':
                            co, ti = a.get('company') or '', a.get('title') or ''
                            act_txt.append('Logged %s: %s at %s. %s' % (a.get('status') or '', ti, co, a.get('note') or ''))
                            lks = [k for k in [link_key(a.get('url'))] if k]
                            jid = self.find_job(lks, name_key(co, ti), sid)
                            if jid:
                                job_id = jid
                                j = self.jobs[jid]
                                if j.get('session_id') == sid and j.get('at'):
                                    anchors.append((pos, j['at']))
                            else:
                                key = name_key(co, ti) or (lks[0] if lks else '') or squash(co + ti)
                                if key:
                                    unlogged.setdefault(key, []).append((sid, pos, a, url))
                        elif a.get('type') in ('type', 'fill', 'choose', 'select') and a.get('text') and len(str(a.get('text'))) < 200:
                            pass  # typed values stay out of the index: they can be personal and add nothing to a search
                    rows.append([sid, pos, last_step, str(x.get('run') or ''), 'step', url, x.get('title') or '',
                                 clean_thought(x.get('thought')), ' '.join(act_txt), link_key(url), job_id, None])
                elif kind in ('note', 'verdict', 'plan', 'result'):
                    text = x.get('text') or ''
                    if kind == 'verdict':
                        text = '%s. %s' % (x.get('item') or '', x.get('why') or '')
                    elif kind == 'result':
                        text = 'Run ended (%s): %s' % (x.get('status') or '', x.get('reason') or x.get('answer') or '')
                    elif kind == 'plan':
                        try:
                            text = json.loads(text).get('plan', text)
                        except (ValueError, AttributeError):
                            pass
                        text = str(text)[:4000]
                    url = x.get('url') or ''
                    rows.append([sid, pos, last_step, str(x.get('run') or ''), kind, url, '', str(text), '', link_key(url), None, None])
            # times: Iris keeps none per step, so they are spread between the times known for this session
            anchors = [(0, created)] + sorted(anchors) + [(len(items), updated)]
            anchors = [a for a in anchors if a[1]]
            clean = []
            for a in anchors:
                if not clean or (a[0] >= clean[-1][0] and a[1] >= clean[-1][1]):
                    clean.append(a)
            for r in rows:
                r[11] = interpolate(clean, r[1])
            step_rows += rows
            db.execute('insert or replace into sessions values (?,?,?,?,?)',
                       (sid, (d.get('title') or '')[:300], created, updated, sum(1 for r in rows if r[4] == 'step')))
        self.counts['sessions'] = len(files)
        self.counts['steps'] = len(step_rows)

        # jobs Iris logged in a step that its applications log does not have
        where = {(r[0], r[1]): r for r in step_rows}
        added = 0
        for key, hits in unlogged.items():
            sid, pos, a, url = hits[-1]
            first = hits[0]
            at = (where.get((first[0], first[1])) or [None] * 12)[11]
            upd = (where.get((sid, pos)) or [None] * 12)[11]
            jid = 'history:' + key[:120]
            self.add_job({'id': jid, 'kind': 'history', 'company': a.get('company') or '', 'title': a.get('title') or '',
                          'status': a.get('status') or 'applied', 'at': at, 'updated': upd or at, 'approx_time': 1,
                          'url': a.get('url') or url, 'urls': [u for u in [a.get('url'), url] if u],
                          'note': (a.get('note') or '') + ' (Logged in Iris\'s step %s of session %s, but not in its applications log.)' % (
                              (where.get((sid, pos)) or [None] * 3)[2] or '?', sid),
                          'resume': '', 'session_id': sid, 'reqs': [], 'also_at': []})
            added += 1
        self.counts['history_logged'] = added

        # map steps to jobs by their page, then find pages where Iris saw a confirmation but logged nothing
        for r in step_rows:
            if not r[10] and r[9]:
                r[10] = self.find_job([r[9]], '', r[0]) if r[9] in self.by_link else None
            if not r[10] and r[9] and r[4] == 'step':
                groups.setdefault((r[9]), []).append(r)
        logged_near = {}
        for r in step_rows:
            if r[8]:
                logged_near.setdefault(r[0], []).append((r[1], set(words(r[8]))))
        confirmed = 0
        for lk, rows in groups.items():
            texts = [r[7] for r in rows]
            proof = [t for t in texts if CONFIRMED.search(t) and not NOT_CONFIRMED.search(t)]
            if not proof:
                continue
            # a group whose thoughts say the job was logged or applied before belongs to a logged job
            if any(NOT_CONFIRMED.search(t) and re.search(r'(?i)logged|already applied', t) for t in texts):
                continue
            name = guess_name(proof + texts) or next(
                (r[6] for r in rows if r[6] and JOB_WORD.search(r[6]) and not NOT_A_NAME.match(r[6])), '')
            if not name:
                continue  # no role named: the steps stay searchable under "In Iris's history"
            sid = rows[-1][0]
            lo, hi = rows[0][1] - 25, rows[-1][1] + 25
            mine = set(words(name + ' ' + ' '.join(texts[:3])))
            if any(lo <= p <= hi and len(mine & w) >= 3 for p, w in logged_near.get(sid, [])):
                continue  # logged around here under another link
            jid = 'page:' + lk[:150]
            self.add_job({'id': jid, 'kind': 'history', 'company': '', 'title': name,
                          'status': 'applied', 'at': rows[0][11], 'updated': rows[-1][11], 'approx_time': 1,
                          'url': rows[-1][5], 'urls': [rows[-1][5]],
                          'note': 'Iris saw this application go through (steps %s to %s of session %s) but did not log it. Its words: "%s"' % (
                              rows[0][2], rows[-1][2], sid, proof[-1][:400]),
                          'resume': '', 'session_id': sid, 'reqs': [], 'also_at': []})
            for r in rows:
                r[10] = jid
            confirmed += 1
        self.counts['history_confirmed'] = confirmed

        db.executemany('insert into steps (session_id,pos,step,run,kind,url,title,text,action,link_key,job_id,at) '
                       'values (?,?,?,?,?,?,?,?,?,?,?,?)', step_rows)
        for jid, n in db.execute('select job_id, count(*) from steps where job_id is not null group by job_id').fetchall():
            if jid in self.jobs:
                self.jobs[jid]['steps'] = n

    # -- descriptions
    def postings(self):
        if os.path.isdir(self.resumes):
            for folder in sorted(glob.glob(os.path.join(self.resumes, '*', ''))):
                jd = os.path.join(folder, 'jd.txt')
                if not os.path.exists(jd):
                    continue
                name = os.path.basename(folder.rstrip('/\\'))
                job = (read_json(os.path.join(folder, 'job.json'), tries=1) or {}).get('job') or {}
                parts = name[11:].split(' - ', 1)  # "2026-11-06 Company - Title"
                pdfs = sorted(glob.glob(os.path.join(folder, '*.pdf')))
                with open(jd, encoding='utf-8', errors='replace') as f:
                    text = f.read().strip()
                yield {'at': ms(os.path.getmtime(jd)), 'company': job.get('company') or parts[0],
                       'title': job.get('title') or (parts[1] if len(parts) > 1 else ''), 'url': job.get('url') or '',
                       'source': 'resume folder', 'text': text, 'resume': pdfs[0] if pdfs else ''}
        for p in read_jsonl(os.path.join(self.iris, 'iris-postings.jsonl')):
            yield {'at': ms(p.get('at')), 'company': p.get('company') or '', 'title': p.get('title') or '', 'url': p.get('url') or '',
                   'source': 'iris', 'text': p.get('text') or ''}
        for path in self.extra:
            for p in read_jsonl(path):
                yield {'at': ms(p.get('at')), 'company': p.get('company') or '', 'title': p.get('title') or '', 'url': p.get('url') or '',
                       'source': 'recovered', 'text': p.get('text') or '', 'application': p.get('application')}

    def load_postings(self):
        rank = {'resume folder': 3, 'iris': 2, 'recovered': 1}
        unlinked = {}
        n = 0
        for p in self.postings():
            text = (p.get('text') or '').strip()
            if len(text) < 80:
                continue
            n += 1
            lk = link_key(p['url'])
            jid = p.get('application') if p.get('application') in self.jobs else None
            jid = jid or self.find_job([lk] if lk else [], name_key(p['company'], p['title']))
            if not jid:
                key = lk or ('posting:' + squash(p['title'])[:80] + squash(text[:200])[:40])
                old = unlinked.get(key)
                if not old or len(text) > len(old['text']):
                    unlinked[key] = dict(p, text=text, lk=lk)
                continue
            j = self.jobs[jid]
            j['description_count'] = j.get('description_count', 0) + 1
            better = (rank[p['source']], len(text)) > (rank.get(j.get('description_source'), 0), len(j.get('description') or ''))
            if better:
                j['description'], j['description_source'], j['description_url'] = text, p['source'], p['url']
            if p.get('resume') and (not j.get('resume') or 'Iris Resumes' not in j['resume']):
                j['resume'] = p['resume']
        self.counts['postings'] = n
        # postings no job points to: searchable too, as pages Iris read
        for key, p in unlinked.items():
            jid = 'posting:' + key[:150]
            self.add_job({'id': jid, 'kind': 'posting', 'company': p['company'], 'title': p['title'] or p['url'],
                          'status': 'seen', 'at': p['at'], 'updated': p['at'], 'url': p['url'], 'urls': [p['url']],
                          'note': 'A job page Iris read (%s). No application is logged for it.' % p['source'], 'resume': p.get('resume') or '',
                          'session_id': '', 'reqs': [], 'also_at': [], 'description': p['text'],
                          'description_source': p['source'], 'description_url': p['url'], 'description_count': 1})
        self.counts['postings_unlinked'] = len(unlinked)

    # -- emails
    def load_emails(self, db):
        rows = []
        for e in read_jsonl(self.emails_path):
            subj = e.get('subject') or ''
            m = re.search(r'(?i)(?:application (?:sent|submitted) to|thank you for applying (?:to|at)|your application (?:to|at|with)|'
                          r'applying (?:to|at|with)|interest in)\s+(.+?)(?:\s+[-—–|!:]|\s+here.s what|\s+for the|$)', subj)
            company = m.group(1).strip(' .!') if m else ''
            at = ms(e.get('at') or e.get('date'))
            jid = None
            ck = company_key(company)
            if ck:
                cands = [j for j in self.jobs.values() if j['company_key'] and (j['company_key'] == ck or ck in j['company_key'] or j['company_key'] in ck)]
                if cands:
                    jid = min(cands, key=lambda j: abs((j.get('at') or 0) - (at or 0)))['id']
                    self.jobs[jid]['emails'] = self.jobs[jid].get('emails', 0) + 1
            rows.append((str(e.get('id') or ''), at, e.get('from') or e.get('sender') or '', subj, e.get('snippet') or '',
                         e.get('link') or e.get('url') or '', company, jid))
        db.executemany('insert into emails (id,at,sender,subject,snippet,link,company,job_id) values (?,?,?,?,?,?,?,?)', rows)
        db.execute("insert into emails_fts(emails_fts) values('rebuild')")
        self.counts['emails'] = len(rows)

    # -- write
    def write_jobs(self, db):
        rows, names, descs = [], [], []
        for rid, j in enumerate(sorted(self.jobs.values(), key=lambda j: (j.get('updated') or j.get('at') or 0)), 1):
            rows.append((rid, j['id'], j['kind'], j['company'], j['title'], j['status'], j.get('at'), j.get('updated'),
                         j.get('approx_time', 0), j.get('url') or '', json.dumps(j.get('urls') or []), site_of(j.get('url') or ''),
                         j.get('note') or '', j.get('resume') or '', j.get('session_id') or '', json.dumps(j.get('reqs') or []),
                         json.dumps(j.get('also_at') or []), ' '.join(j.get('link_keys') or []), j['name_key'], j['company_key'],
                         j.get('description'), j.get('description_url'), j.get('description_source'), j.get('description_count', 0),
                         j.get('steps', 0), j.get('emails', 0)))
            extra = ' '.join(filter(None, [' '.join(j.get('reqs') or []), ' '.join(j.get('link_keys') or []),
                                           site_of(j.get('url') or ''), j['company_key']] + list(j.get('urls') or [])[1:]))
            names.append((rid, j['company'], j['title'], j.get('url') or '', j.get('note') or '', extra))
            if j.get('description'):
                descs.append((rid, j['description']))
        db.executemany('insert into jobs values (%s)' % ','.join('?' * 26), rows)
        db.executemany('insert into jobs_name (rowid, company, title, url, note, extra) values (?,?,?,?,?,?)', names)
        db.executemany('insert into jobs_desc (rowid, description) values (?,?)', descs)
        self.counts['jobs'] = len(rows)
        self.counts['descriptions'] = len(descs)


def interpolate(anchors, pos):
    if not anchors:
        return None
    if pos <= anchors[0][0]:
        return anchors[0][1]
    for (p0, t0), (p1, t1) in zip(anchors, anchors[1:]):
        if p0 <= pos <= p1:
            return int(t0 + (t1 - t0) * ((pos - p0) / (p1 - p0) if p1 > p0 else 0))
    return anchors[-1][1]


def build(out, iris=None, resumes=None, extra=None, emails=None, log=print):
    iris = iris or default_iris_dir()
    resumes = resumes or default_resumes_dir()
    extra = default_extra() if extra is None else extra
    emails = emails or default_emails()
    t0 = time.time()
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    tmp = out + '.building'
    for p in (tmp, tmp + '-journal'):
        if os.path.exists(p):
            os.remove(p)
    db = sqlite3.connect(tmp)
    db.execute('pragma journal_mode=off')
    db.execute('pragma synchronous=off')
    db.executescript(SCHEMA)
    b = Builder(iris, resumes, extra, emails, log)
    b.load_applications()
    b.drop_generic_links()
    b.load_sessions(db)
    b.load_postings()
    b.load_emails(db)
    b.write_jobs(db)
    b.counts['seconds'] = round(time.time() - t0, 1)
    meta = {'built_at': int(time.time() * 1000), 'iris_dir': iris, 'resumes_dir': resumes, 'emails_file': emails,
            'counts': b.counts, 'version': 1}
    db.executemany('insert into meta values (?,?)', [(k, json.dumps(v)) for k, v in meta.items()])
    db.execute("insert into jobs_name(jobs_name) values('optimize')")
    db.commit()
    db.execute('vacuum')
    db.close()
    os.replace(tmp, out)
    log('index built in %ss: %s' % (b.counts['seconds'], ', '.join('%s %s' % (k, v) for k, v in b.counts.items() if k != 'seconds')))
    return meta


def main():
    ap = argparse.ArgumentParser(description='Build the Iris job tracker index (reads Iris files, never writes them).')
    ap.add_argument('--out', default=os.path.join(default_cache_dir(), 'index.db'))
    ap.add_argument('--iris', default=None, help="Iris's data folder")
    ap.add_argument('--resumes', default=None, help='the resume folders (one per tailored resume, with jd.txt)')
    ap.add_argument('--extra', nargs='*', default=None, help='more postings files (JSON lines with url, title, text)')
    ap.add_argument('--emails', default=None, help='emails to search (JSON lines with at, from, subject, snippet, link)')
    ap.add_argument('--nice', action='store_true', help='run at low priority so Iris is not slowed down')
    a = ap.parse_args()
    if a.nice and hasattr(os, 'nice'):
        os.nice(10)
    build(a.out, a.iris, a.resumes, a.extra, a.emails)


if __name__ == '__main__':
    main()
