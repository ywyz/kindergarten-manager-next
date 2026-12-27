"""Authenticated date stream and durable operation journal."""
from datetime import date
from hashlib import sha256
import http.client
import json
import re
import secrets

from fastapi import HTTPException


def check(ok):
    if not ok:
        raise HTTPException(409, "COPY_CHANGED")


def number(x, minimum=0):
    return type(x) is int and minimum <= x < 2**53


def valid_day(day):
    try:
        return isinstance(day, str) and date.fromisoformat(day).isoformat() == day
    except ValueError:
        return False


def identifier(plan):
    return isinstance(plan, str) and re.fullmatch('[0-9a-f]{32}', plan)


def digest(body):
    return sha256(body.encode('utf-8')).hexdigest()


def encode(obj):
    return json.dumps(obj, sort_keys=True, separators=(',', ':'))


def event(row):
    check(isinstance(row, dict))
    deleted = row.get('kind') == 'delete'
    fields = set('schema status date plan_id version result_version baseline op_no content_fp position kind'.split())
    if not deleted:
        fields.add('body')
    check(row.keys() == fields and type(row['schema']) is int and row['schema'] == 1
          and row['status'] == 'matched' and row['kind'] in ('upsert', 'delete')
          and valid_day(row['date']) and identifier(row['plan_id'])
          and number(row['position'], 1) and number(row['baseline']) and number(row['version'], 1)
          and number(row['result_version'], 1) and row['version'] == row['result_version'] == row['baseline']+1
          and isinstance(row['op_no'], str) and re.fullmatch('[A-Za-z0-9][A-Za-z0-9_-]{0,31}', row['op_no']))
    body = row.get('body', '')
    check(isinstance(body, str) and (deleted or 0 < len(body) <= 100000) and digest(body) == row['content_fp'])
    return row


def first(db, sql, *args):
    return db.exec_driver_sql(sql, args).mappings().first()


def active(db, owner, day):
    return first(db, "SELECT * FROM personal_job WHERE owner=? AND day=? AND status!='confirmed'", owner, day)


def protected(db, owner):
    return bool(first(db, "SELECT 1 FROM personal_input WHERE owner=? UNION ALL SELECT 1 FROM personal_job "
                     "WHERE owner=? AND status!='confirmed' LIMIT 1", owner, owner))


def store_input(db, owner, data):
    day, body, plan, base = (data.get(k) for k in ('date', 'body', 'plan_id', 'baseline'))
    check(valid_day(day) and isinstance(body, str) and len(body) <= 100000 and number(base)
          and (identifier(plan) if base else plan is None))
    old = first(db, 'SELECT * FROM personal_input WHERE owner=? AND day=?', owner, day)
    check(not old or (old['plan'], old['baseline']) == (plan, base))
    db.exec_driver_sql('INSERT INTO personal_input VALUES (?,?,?,?,?) ON CONFLICT(owner,day) '
                       'DO UPDATE SET body=excluded.body', (owner, day, plan, base, body))


class PersonalDaily:
    def __init__(self, copy, owner):
        self.copy, self.owner, self.ticket = copy, owner, copy.ticket
        self.engine = copy.engine
        self.work = copy.auth['identity']['date']
        self.selected = None

    def bound(self):
        self.copy._bound(self.ticket)

    def request(self, path, data=None):
        self.bound()
        answer = self.copy.connection.request('personal/'+path, data)
        self.bound()
        self.copy._verify()
        return answer

    def progress(self, db):
        return first(db, 'SELECT * FROM personal_progress WHERE owner=?', self.owner)

    def head(self, db, day):
        row = first(db, 'SELECT document FROM personal_event WHERE owner=? AND day=? ORDER BY version DESC LIMIT 1',
                    self.owner, day)
        return event(json.loads(row['document'])) if row else None

    def view(self, day):
        with self.engine.connect() as db:
            progress = self.progress(db)
            remote = self.head(db, day)
            draft = first(db, 'SELECT * FROM personal_input WHERE owner=? AND day=?', self.owner, day)
            job = active(db, self.owner, day)
            last = first(db, "SELECT * FROM personal_job WHERE owner=? AND day=? AND status='confirmed' "
                         "ORDER BY baseline DESC LIMIT 1", self.owner, day)
            source = draft or job
            deleted = bool(remote and remote['kind'] == 'delete')
            version = remote['version'] if remote else 0
            plan = remote['plan_id'] if remote else None
            ahead = last and last['baseline'] >= version
            if ahead:
                check(not deleted)
                remote = event(dict(json.loads(last['receipt']), body=last['body']))
                plan, version = remote['plan_id'], remote['version']
            status = job['status'] if job else ('confirmed' if last and last['baseline']+1 == version else 'received' if remote else 'empty')
            if draft and not job:
                status = 'draft' if (draft['plan'], draft['baseline']) == (plan, version) else 'conflict'
            body = source['body'] if source else last['body'] if ahead else (remote or {}).get('body', '')
            self.bound()
            return dict(date=day, plan_id=source['plan'] if source else plan,
                        baseline=source['baseline'] if source else version, body=body, status=status,
                        deleted=deleted, remote=remote, op_no=(job or last or {}).get('op'),
                        position=progress['position'] if progress else 0, more=bool(progress and progress['more']),
                        draft=bool(draft), pending=bool(job), offline=self.copy.offline)

    def write(self, data, save):
        day = data['date']
        with self.engine.begin() as db:
            check(not active(db, self.owner, day))
            store_input(db, self.owner, data)
            if save:
                progress = self.progress(db)
                check(not progress or not progress['more'])
                body, base, plan = data['body'], data['baseline'], data['plan_id']
                check(body)
                head = self.head(db, day)
                check(not head or head['kind'] != 'delete')
                latest = first(db, "SELECT * FROM personal_job WHERE owner=? AND day=? AND status='confirmed' "
                               "ORDER BY baseline DESC LIMIT 1", self.owner, day)
                if latest and (not head or latest['baseline'] >= head['version']):
                    head = event(dict(json.loads(latest['receipt']), body=latest['body']))
                check(head and head['plan_id'] == plan and head['version'] == base if base else not head)
                db.exec_driver_sql("INSERT INTO personal_job VALUES (?,?,?,?,?,?,?,'pending',NULL)",
                                   (self.owner, day, secrets.token_hex(16), plan, base, body, digest(body)))
                db.exec_driver_sql('DELETE FROM personal_input WHERE owner=? AND day=?', (self.owner, day))
            self.bound()

    def apply(self, db, row, previous):
        pos, day, plan = row['position'], row['date'], row['plan_id']
        check(pos > previous and (day == self.work) == (plan == self.copy.auth['plan_id']))
        check(day != self.work or row['kind'] == 'upsert')
        # On replay compare the full previously committed prefix, including tombstones.
        old = first(db, 'SELECT position,document FROM personal_event WHERE owner=? AND position>? ORDER BY position LIMIT 1',
                    self.owner, previous)
        if old:
            check(old['position'] == pos and old['document'] == encode(row))
            return pos
        head = self.head(db, day)
        if head:
            check(head['plan_id'] == plan and head['version'] == row['baseline'] and head['kind'] != 'delete')
        else:
            check(row['baseline'] == 0 and row['kind'] == 'upsert')
        local = first(db, "SELECT receipt FROM personal_job WHERE owner=? AND day=? AND baseline=? AND status='confirmed'",
                      self.owner, day, row['baseline'])
        if local:
            check(local['receipt'] == encode({k: v for k, v in row.items() if k != 'body'}))
        db.exec_driver_sql('INSERT INTO personal_event VALUES (?,?,?,?,?,?,?)',
                           (self.owner, pos, day, plan, row['version'], row['op_no'], encode(row)))
        db.exec_driver_sql("UPDATE personal_job SET status='conflict' WHERE owner=? AND day=? AND status='pending' AND baseline<?",
                           (self.owner, day, row['version']))
        return pos

    def restored_receipts(self, rows):
        # A separately restored backup can precede the pending -> unknown
        # commit. Do not turn a matching server operation into a conflict,
        # and never treat the change feed alone as an acknowledgement.
        matches = {}
        for row in rows:
            with self.engine.connect() as db:
                job = active(db, self.owner, row['date'])
            if not job or job['status'] != 'pending' or job['op'] != row['op_no']:
                continue
            receipt = {k: v for k, v in row.items() if k != 'body'}
            check(self.lookup(job, receipt, restored=True))
            matches[job['op']] = encode(receipt)
        return matches

    def pull(self, limit=20):
        with self.engine.connect() as db:
            before = self.progress(db)
        cursor = before['cursor'] if before else ''
        path = 'changes?limit='+str(limit)
        try:
            page = self.request(path+('&cursor='+cursor if cursor else ''))
        except HTTPException as exc:
            if not cursor or exc.status_code != 410 or exc.detail != 'CURSOR_EXPIRED':
                raise
            self.copy._verify()
            cursor = ''
            page = self.request(path)
        check(isinstance(page, dict) and set(page) == {'schema','epoch','items','next_cursor','has_more'}
              and type(page['schema']) is int and page['schema'] == 1 and type(page['has_more']) is bool
              and isinstance(page['epoch'], str) and page['epoch'] and (not cursor or page['epoch'] == before['epoch'])
              and isinstance(page['next_cursor'], str) and re.fullmatch('[a-zA-Z0-9._~-]+', page['next_cursor'])
              and isinstance(page['items'], list) and len(page['items']) <= limit
              and (not page['has_more'] or page['items']) and (not page['items'] or cursor != page['next_cursor']))
        pos = before['position'] if cursor else 0
        items = [event(item) for item in page['items']]
        matches = self.restored_receipts(items)
        with self.engine.begin() as db:
            check(self.progress(db) == before)
            for op, receipt in matches.items():
                changed = db.exec_driver_sql("UPDATE personal_job SET status='confirmed',receipt=? "
                                             "WHERE owner=? AND op=? AND status='pending'", (receipt, self.owner, op))
                check(changed.rowcount == 1)
            for item in items:
                pos = self.apply(db, item, pos)
            if not page['has_more']:
                check(not first(db, 'SELECT 1 FROM personal_event WHERE owner=? AND position>?', self.owner, pos))
                check(not first(db, "SELECT 1 FROM personal_job j LEFT JOIN personal_event e "
                                "ON j.owner=e.owner AND j.op=e.op WHERE j.owner=? AND j.status='confirmed' "
                                "AND e.op IS NULL LIMIT 1", self.owner))
            db.exec_driver_sql('INSERT OR REPLACE INTO personal_progress VALUES (?,?,?,?,?)',
                               (self.owner, page['epoch'], page['next_cursor'], pos, int(page['has_more'])))
            self.bound()
        return page['has_more']

    def finish(self, job, status, receipt=None):
        with self.engine.begin() as db:
            changed = db.exec_driver_sql("UPDATE personal_job SET status=?,receipt=? WHERE owner=? AND op=? AND status='unknown'",
                                         (status, encode(receipt) if receipt else None, self.owner, job['op']))
            check(changed.rowcount == 1)
            self.bound()

    def lookup(self, job, sent=None, *, restored=False):
        receipt = self.request('operations/'+job['op'])
        if receipt == {'schema': 1, 'status': 'unknown'} and type(receipt['schema']) is int:
            return False
        check(isinstance(receipt, dict) and 'body' not in receipt and (sent is None or encode(sent) == encode(receipt)))
        row = event(dict(receipt, body=job['body']))
        check(row['date'] == job['day'] and row['baseline'] == job['baseline'] and row['op_no'] == job['op']
              and row['content_fp'] == job['digest'] and (not job['plan'] or job['plan'] == row['plan_id'])
              and row['plan_id'] != self.copy.auth['plan_id'])
        actual = self.request('daily/%s/versions/%d' % (row['plan_id'], row['version']))
        check(encode(actual) == encode(row))
        if not restored:
            self.finish(job, 'confirmed', receipt)
        return True

    def resolve(self):
        with self.engine.connect() as db:
            jobs = db.exec_driver_sql("SELECT * FROM personal_job WHERE owner=? AND status='unknown' ORDER BY rowid",
                                      (self.owner,)).mappings().all()
        return all(self.lookup(job) for job in jobs)

    def send(self, day):
        with self.engine.begin() as db:
            job = active(db, self.owner, day)
            if not job or job['status'] != 'pending':
                return
            check(digest(job['body']) == job['digest'])
            changed = db.exec_driver_sql("UPDATE personal_job SET status='unknown' WHERE owner=? AND op=? AND status='pending'",
                                         (self.owner, job['op']))
            check(changed.rowcount == 1)
            self.bound()
        auth = self.copy.auth
        data = dict(schema=1, identity=auth['identity'], key_version=auth['key_version'], date=day,
                    plan_id=job['plan'], baseline=job['baseline'], op_no=job['op'], body=job['body'], content_fp=job['digest'])
        try:
            self.bound()
            receipt = self.copy.connection.request('personal/daily/versions', data)
        except HTTPException as exc:
            if exc.status_code == 409 and exc.detail in ('VERSION_CONFLICT', 'OP_CONFLICT'):
                self.copy._verify()
                self.finish(job, 'conflict')
                return
            if exc.status_code == 422:
                self.copy._verify()
                self.finish(job, 'failed')
                return
            raise
        self.bound()
        self.copy._verify()
        check(isinstance(receipt, dict))
        self.lookup(job, receipt)

    def automatic(self):
        with self.engine.connect() as db:
            job = first(db, "SELECT day FROM personal_job WHERE owner=? AND status='pending' ORDER BY rowid LIMIT 1", self.owner)
        if job and not self.pull():
            self.send(job['day'])
            with self.engine.connect() as db:
                result = active(db, self.owner, job['day'])
            if not result or result['status'] == 'conflict':
                self.pull()

    def run(self, action, data):
        day = data.get('date')
        limit = data.get('limit', 20)
        fields = {'date', 'ticket', 'revision'}
        if action in ('personal-stage', 'personal-save'):
            fields.update(('body', 'baseline', 'plan_id'))
        elif action == 'personal-upload':
            fields.add('op_no')
        elif action == 'personal-pull' and 'limit' in data:
            fields.add('limit')
        check(data.keys() == fields and valid_day(day) and day != self.work and number(limit, 1) and limit <= 50)
        with self.engine.connect() as db:
            mode, revision = self.copy._choice(db)
            check(mode in ('auto', 'manual') and number(data['revision']) and data['revision'] == revision)
            job = active(db, self.owner, day)
        self.selected = day
        if action == 'personal-upload':
            check(job and job['op'] == data['op_no'] and job['status'] == 'pending')
        if action in ('personal-stage', 'personal-save'):
            self.write(data, action == 'personal-save')
        elif action != 'personal-read':
            check(action in ('personal-upload', 'personal-pull', 'personal-lookup'))
            try:
                self.copy._verify()
                if self.copy._snapshot()['next_status'] == 'unknown':
                    if self.copy.deliver(self.ticket, True)['next_status'] == 'unknown':
                        return dict(self.view(day), unresolved=True)
                if not self.resolve():
                    return dict(self.view(day), unresolved=True)
                more = self.pull(limit)
                if action == 'personal-upload' and not more:
                    self.send(day)
                    with self.engine.connect() as db:
                        current = active(db, self.owner, day)
                    if not current or current['status'] == 'conflict':
                        self.pull(limit)
            except (OSError, http.client.HTTPException):
                self.copy.offline = True
        return self.view(day)
