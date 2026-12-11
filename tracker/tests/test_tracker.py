"""Tests for the Iris job tracker, on made-up data.   python3 -m unittest discover tracker/tests"""
import json, os, shutil, sys, tempfile, unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
import build_index as B  # noqa: E402
import search as S  # noqa: E402

T0 = 1795500000000  # some day in November 2026, ms


def write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as f:
        f.write(data if isinstance(data, str) else json.dumps(data))


class Fixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp(prefix='tracker-test-')
        iris = os.path.join(cls.dir, 'Iris')
        resumes = os.path.join(cls.dir, 'Resumes')
        apps = [
            {'id': 'a1', 'at': T0, 'updated': T0, 'status': 'applied', 'company': 'SkyLark Robotics, Inc.',
             'title': 'Backend Engineer', 'url': 'https://boards.greenhouse.io/skylark/jobs/4455667', 'note': 'Submitted via Greenhouse.',
             'resume': '', 'sessionId': 's1'},
            {'id': 'a2', 'at': T0 + 3600000, 'updated': T0 + 3600000, 'status': 'skipped', 'company': 'Northwind LLC',
             'title': 'Data Analyst', 'url': 'https://www.indeed.com/viewjob?jk=abc123def456', 'note': 'Requires clearance.',
             'resume': '', 'sessionId': 's1'},
            {'id': 'a3', 'at': T0 + 7200000, 'updated': T0 + 7200000, 'status': 'needs_you', 'company': 'Contoso',
             'title': 'C++ Developer', 'url': 'https://contoso.wd5.myworkdayjobs.com/en-US/careers/job/Houston-TX/C---Developer_R12345/apply',
             'note': 'Email code needed | earlier: Started on Workday', 'resume': '', 'sessionId': 's1', 'requisitionIds': ['R12345']},
        ]
        write(os.path.join(iris, 'iris-applications.json'), {'items': apps})
        steps = [
            {'kind': 'user', 'text': 'apply to jobs'},
            {'kind': 'step', 'step': 1, 'run': '1', 'url': 'https://boards.greenhouse.io/skylark/jobs/4455667', 'title': 'Backend Engineer',
             'thought': '(high) SkyLark Robotics posting is open.', 'actions': []},
            {'kind': 'step', 'step': 2, 'run': '1', 'url': 'https://boards.greenhouse.io/skylark/jobs/4455667', 'title': 'Thanks',
             'thought': '(high) Application submitted. Logging it.',
             'actions': [{'type': 'log_application', 'status': 'applied', 'company': 'SkyLark Robotics, Inc.', 'title': 'Backend Engineer',
                          'url': 'https://boards.greenhouse.io/skylark/jobs/4455667', 'note': 'Submitted via Greenhouse.'}]},
            # logged in a step, missing from the log
            {'kind': 'step', 'step': 3, 'run': '1', 'url': 'https://jobs.lever.co/fabrikam/1111-2222', 'title': 'Fabrikam',
             'thought': '(high) Done.', 'actions': [{'type': 'log_application', 'status': 'applied', 'company': 'Fabrikam',
                                                      'title': 'Platform Engineer', 'url': 'https://jobs.lever.co/fabrikam/1111-2222',
                                                      'note': 'Lever form sent.'}]},
            # applied on Handshake, never logged at all
            {'kind': 'step', 'step': 10, 'run': '1', 'url': 'https://app.joinhandshake.com/job-search/9876543?page=2', 'title': 'Jobs | Handshake',
             'thought': '(medium) Acme Forge Java API Developer is full-time, Richmond VA, a different title from the role already applied.', 'actions': []},
            {'kind': 'step', 'step': 11, 'run': '1', 'url': 'https://app.joinhandshake.com/job-search/9876543?page=2', 'title': 'Jobs | Handshake',
             'thought': "(medium) The 'Application submitted!' toast is the stale one from before.", 'actions': []},
            {'kind': 'step', 'step': 12, 'run': '1', 'url': 'https://app.joinhandshake.com/job-search/9876543?page=2', 'title': 'Jobs | Handshake',
             'thought': "(high) The 'Withdraw application' button confirms Acme Forge Java API Developer was submitted.", 'actions': []},
            # a confirmation for a job that was logged elsewhere: not a new job
            {'kind': 'step', 'step': 20, 'run': '1', 'url': 'https://app.joinhandshake.com/job-search/5555555', 'title': 'Jobs | Handshake',
             'thought': '(high) Northwind already applied, application submitted earlier.', 'actions': []},
            {'kind': 'verdict', 'item': 'Contoso C++ Developer', 'why': 'Workday asked for an email code.', 'url': ''},
        ]
        write(os.path.join(iris, 'iris-sessions', 's1.json'),
              {'id': 's1', 'title': 'apply to jobs', 'created': T0 - 600000, 'updated': T0 + 8000000, 'items': steps})
        write(os.path.join(iris, 'iris-postings.jsonl'), '\n'.join(json.dumps(p) for p in [
            {'at': T0, 'url': 'https://boards.greenhouse.io/skylark/jobs/4455667', 'title': 'Backend Engineer at SkyLark',
             'text': 'SkyLark builds warehouse robots. You will write Python and Kubernetes services for our fleet. ' * 3},
            {'at': T0, 'url': 'https://example.com/careers/role/42', 'title': 'Quantum Widget Engineer',
             'text': 'An unrelated posting about quantum widgets and cryogenic systems that nobody applied to. ' * 3},
        ]) + '\n{"cut short')
        write(os.path.join(resumes, '2026-11-20 Northwind LLC - Data Analyst', 'jd.txt'),
              'Northwind needs a data analyst fluent in SQL and Tableau, with a security clearance. ' * 3)
        write(os.path.join(resumes, '2026-11-20 Northwind LLC - Data Analyst', 'job.json'),
              {'job': {'company': 'Northwind LLC', 'title': 'Data Analyst', 'url': 'https://www.indeed.com/viewjob?jk=abc123def456'}})
        write(os.path.join(resumes, '2026-11-20 Northwind LLC - Data Analyst', 'Resume.pdf'), '%PDF-1.4')
        emails = os.path.join(cls.dir, 'emails.jsonl')
        write(emails, json.dumps({'id': 'm1', 'at': T0 + 100, 'from': 'notify@handshake.example',
                                  'subject': 'Application sent to Acme Forge LLC — here is what is next', 'snippet': 'Your application was sent'}))
        cls.db_path = os.path.join(cls.dir, 'index.db')
        cls.meta = B.build(cls.db_path, iris, resumes, [], emails, log=lambda *a: None)
        cls.db = S.connect(cls.db_path)

    @classmethod
    def tearDownClass(cls):
        cls.db.close()
        shutil.rmtree(cls.dir, ignore_errors=True)

    def titles(self, q, **f):
        return [(j['company'], j['title']) for j in S.search(self.db, q, f)['jobs']]


class Keys(unittest.TestCase):
    def test_links_name_one_posting(self):
        self.assertEqual(B.link_key('https://app.joinhandshake.com/job-search/11315977?query=x&page=2'), 'handshake/11315977')
        self.assertEqual(B.link_key('https://uh.joinhandshake.com/stu/jobs/11315977'), 'handshake/11315977')
        self.assertEqual(B.link_key('https://www.indeed.com/jobs?q=ml&l=Houston&vjk=1A2B3C4D5E6F7A8B'), 'indeed/1a2b3c4d5e6f7a8b')
        self.assertIsNone(B.link_key('https://www.indeed.com/jobs?q=ml&l=Houston'))
        self.assertEqual(B.link_key('https://www.linkedin.com/jobs/view/software-engineer-at-x-4012345678/'), 'linkedin/4012345678')
        self.assertEqual(B.link_key('https://job-boards.greenhouse.io/embed/job_app?for=x&token=8888721002'), 'greenhouse/8888721002')
        self.assertEqual(B.link_key('https://jobs.lever.co/acme/0f7d1e01-1f74/apply'), 'lever/0f7d1e01-1f74')
        self.assertEqual(B.link_key('https://intel.wd1.myworkdayjobs.com/en-US/External/job/US-Oregon/Cloud-Developer_JR0272010/apply/applyManually'),
                         'workday/intel/jr0272010')
        self.assertIsNone(B.link_key('https://mail.google.com/mail/u/0/#inbox'))
        self.assertIsNone(B.link_key('https://example.com/careers'))
        self.assertEqual(B.link_key('https://example.com/careers/role/42/apply'), 'example.com/careers/role/42')

    def test_company_suffixes_do_not_matter(self):
        self.assertEqual(B.company_key('Acme Foundry LLC'), B.company_key('Acme Foundry'))
        self.assertEqual(B.company_key('SkyLark Robotics, Inc.'), 'skylarkrobotics')

    def test_names_need_a_role(self):
        self.assertEqual(B.guess_name(['(medium) Acme Foundry Java API Developer is full-time, $90-100K/yr']), 'Acme Foundry Java API Developer')
        self.assertEqual(B.guess_name(['Globex Applied Data Scientist, Austin TX, full-time']), 'Globex Applied Data Scientist')
        self.assertEqual(B.guess_name(['Address Line 1 is required']), '')
        self.assertEqual(B.guess_name(['Initech is logged. Next job.']), '')


class Build(Fixture):
    def test_counts(self):
        c = self.meta['counts']
        self.assertEqual(c['logged'], 3)
        self.assertEqual(c['history_logged'], 1)     # Fabrikam
        self.assertEqual(c['history_confirmed'], 1)  # Acme Forge on Handshake; Northwind "already applied" is not new
        self.assertEqual(c['emails'], 1)

    def test_descriptions_attach_to_their_job(self):
        d = S.job_detail(self.db, 'a1')
        self.assertIn('warehouse robots', d['description'])
        n = S.job_detail(self.db, 'a2')
        self.assertEqual(n['description_source'], 'resume folder')  # the resume folder's copy wins
        self.assertTrue(n['resume'].endswith('Resume.pdf'))

    def test_steps_link_to_jobs(self):
        d = S.job_detail(self.db, 'a1')
        self.assertEqual([s['step'] for s in d['history']], [1, 2])
        self.assertEqual(d['notes'], ['Submitted via Greenhouse.'])
        self.assertEqual(S.job_detail(self.db, 'a3')['notes'], ['Email code needed', 'Started on Workday'])


class Search(Fixture):
    def test_exact_and_partial_words(self):
        self.assertEqual(self.titles('skylark')[0], ('SkyLark Robotics, Inc.', 'Backend Engineer'))
        self.assertEqual(self.titles('sky')[0][0], 'SkyLark Robotics, Inc.')     # part of a word
        self.assertEqual(self.titles('backend skylark')[0][1], 'Backend Engineer')  # any order

    def test_llc_and_inc_never_rule_a_job_out(self):
        self.assertIn(('', 'Acme Forge Java API Developer'), self.titles('acme forge llc'))
        self.assertEqual(self.titles('northwind inc')[0][0], 'Northwind LLC')

    def test_jobs_iris_did_not_log_are_found(self):
        r = S.search(self.db, 'acme forge')
        top = r['jobs'][0]
        self.assertEqual((top['kind'], top['status'], top['title']), ('history', 'applied', 'Acme Forge Java API Developer'))
        self.assertEqual(top['url'].split('?')[0], 'https://app.joinhandshake.com/job-search/9876543')
        self.assertIn(('Fabrikam', 'Platform Engineer'), self.titles('fabrikam'))
        self.assertTrue(r['history'])   # the steps themselves
        self.assertTrue(r['emails'])    # and the confirmation email

    def test_misspelling(self):
        r = S.search(self.db, 'northwnd')
        self.assertEqual(r['corrected'], {'northwnd': ['northwind']})
        self.assertEqual(r['jobs'][0]['company'], 'Northwind LLC')

    def test_description_words_and_symbols(self):
        self.assertEqual(self.titles('kubernetes')[0][0], 'SkyLark Robotics, Inc.')
        self.assertEqual(self.titles('tableau')[0][0], 'Northwind LLC')
        self.assertEqual(self.titles('c++')[0][1], 'C++ Developer')
        self.assertEqual(self.titles('R12345')[0][0], 'Contoso')             # requisition id

    def test_some_words_when_none_has_all(self):
        r = S.search(self.db, 'skylark tableau')
        self.assertTrue(r['partial'])
        self.assertEqual({j['company'] for j in r['jobs']}, {'SkyLark Robotics, Inc.', 'Northwind LLC'})

    def test_filters_and_pages_read(self):
        self.assertEqual(self.titles('', status='needs_you'), [('Contoso', 'C++ Developer')])
        self.assertEqual(self.titles('quantum'), [])                       # pages read are hidden by default
        self.assertEqual(self.titles('quantum', status='seen')[0][1], 'Quantum Widget Engineer')
        self.assertEqual(len(self.titles('', status='history')), 2)

    def test_nothing(self):
        r = S.search(self.db, 'zzqxj')
        self.assertEqual((r['total'], r['jobs'], r['history']), (0, [], []))


if __name__ == '__main__':
    unittest.main()
