"""Real migrated SQLite and DeviceSync; synthetic transport only."""
from hashlib import sha256
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import HTTPException

from tests.local.test_offline_materials import School, build
from tests.local.test_protected_sync import call, choose, devices, login

DAY = '2026-10-20'
PLAN = 'a'*32
POST = 'personal/daily/versions'


def item(version, body, op=None):
    return dict(schema=1, status='matched', date=DAY, plan_id=PLAN, version=version,
                result_version=version, baseline=version-1, op_no=op or 'other'+str(version),
                content_fp=sha256((body or '').encode()).hexdigest(), position=version*2,
                kind='delete' if body is None else 'upsert', **({} if body is None else dict(body=body)))


def receipt(row):
    return {k: v for k, v in row.items() if k != 'body'}


class Site(School):
    epoch = 'a'
    revoke = hide = mismatch = False

    def __init__(self, name='W1'):
        super().__init__(name)
        self.events = []

    def request(self, path, data=None):
        if not path.startswith('personal/'):
            answer = super().request(path, data)
            if path == 'session':
                answer['personal_schema'] = 1
            return answer
        self.calls.append(path)
        if self.offline:
            raise TimeoutError()
        if path == POST:
            assert data['identity'] == self.auth['identity'] and data['key_version'] == 1
            assert data['date'] == DAY and data['schema'] == 1
            assert data['plan_id'] == (PLAN if self.events else None)
            assert data['baseline'] == len(self.events)
            row = item(len(self.events)+1, data['body'], data['op_no'])
            assert data['content_fp'] == row['content_fp']
            self.events.append(row)
            if self.lost:
                raise ConnectionResetError()
            return receipt(row)
        if path.startswith('personal/operations/'):
            if self.hide:
                return dict(schema=1, status='unknown')
            return receipt(next(r for r in self.events if path.endswith('/'+r['op_no'])))
        if path.startswith('personal/daily/'):
            assert path.startswith('personal/daily/'+PLAN+'/versions/')
            row = self.events[int(path.split('/')[-1])-1]
            return dict(row, body='损坏') if self.mismatch else row
        assert path.startswith('personal/changes?')
        params = parse_qs(urlsplit(path).query)
        cursor = params.get('cursor', [self.epoch+'0'])[0]
        if cursor[0] != self.epoch:
            raise HTTPException(410, 'CURSOR_EXPIRED')
        start = int(cursor[1:])
        rows = self.events[start:start+int(params['limit'][0])]
        if self.revoke:
            self.disabled = True
        return dict(schema=1, items=rows, next_cursor=self.epoch+str(start+len(rows)),
                    epoch=self.epoch, has_more=start+len(rows)<len(self.events))


def opened(devices, mode='manual', site=None):
    garden = site or Site()
    c = build(devices, garden)
    s = choose(c, login(c), mode)
    assert s['personal_schema'] == 1 and not any(k.startswith('personal/') for k in garden.calls)
    return c, s, garden


def act(c, s, action='read', **values):
    return call(c, s, 'personal-'+action, date=DAY, **values)


def write(c, s, body='本机版本', base=0, action='save'):
    return act(c, s, action, plan_id=PLAN if base else None, baseline=base, body=body)


def sql(c, table):
    with c.engine.connect() as db:
        return db.exec_driver_sql('SELECT * FROM personal_'+table).all()


def test_manual_lost_reply_resume_unknown_never_reposts(devices):
    c, s, g = opened(devices)
    draft = write(c, s, action='stage')
    assert draft['draft'] and draft['body'] == '本机版本'
    with pytest.raises(HTTPException):
        call(c, s, 'clear-permission', scope='copy', request_id='test', confirm=True)
    saved = write(c, s)
    assert saved['status'] == 'pending' and not sql(c, 'input')
    call(c, s, 'sync')
    assert POST not in g.calls
    g.lost = True
    lost = act(c, s, 'upload', op_no=saved['op_no'])
    assert lost['status'] == 'unknown' and lost['op_no'] == saved['op_no']
    c.shutdown()
    g.hide = True
    before = len(g.calls)
    c = build(devices, g)
    s = login(c, action='resume')
    assert g.calls[before:][:2] == ['session','personal/operations/'+saved['op_no']]
    assert act(c, s, 'lookup')['unresolved']
    g.hide, g.mismatch = False, True
    with pytest.raises(HTTPException):
        act(c, s, 'lookup')
    assert act(c, s)['status'] == 'unknown'
    g.mismatch = False
    result = act(c, s, 'lookup')
    assert result['status'] == 'confirmed' and result['baseline'] == 1 and result['position'] == 2
    assert result['body'] == '本机版本' and g.calls.count(POST) == 1
    assert s['mode'] == 'manual'
    g.lost = False
    second = write(c, s, '修订', 1)
    assert act(c, s, 'upload', op_no=second['op_no'])['baseline'] == 2
    assert len(sql(c, 'job')) == len(sql(c, 'event')) == 2


def test_two_roots_preference_and_same_day_competition(devices):
    a, sa, ga = opened(devices, 'auto')
    b, sb, gb = opened(devices, site=Site('W2'))
    gb.events = ga.events
    write(a, sa, '甲端')
    local = write(b, sb, '乙端')
    call(a, sa, 'sync')
    assert act(a, sa)['status'] == 'confirmed'
    assert ga.calls.count(POST) == 1 and POST not in gb.calls
    conflict = act(b, sb, 'upload', op_no=local['op_no'])
    assert conflict['status'] == 'conflict' and conflict['body'] == '乙端'
    assert conflict['baseline'] == 0 and conflict['remote']['body'] == '甲端'
    assert conflict['op_no'] == local['op_no'] and POST not in gb.calls
    gb.events.append(item(2, None))
    deleted = act(b, sb, 'pull')
    assert deleted['deleted'] and deleted['body'] == '乙端' and deleted['status'] == 'conflict'
    assert 'body' not in deleted['remote']
    with pytest.raises(HTTPException):
        act(b, sb, 'upload', op_no=local['op_no'])
    assert POST not in gb.calls
    assert act(a, sa, 'pull')['deleted']
    with pytest.raises(HTTPException):
        write(a, sa, '复活', 2)
    assert ga.calls.count(POST) == 1


def test_epoch_replay_corruption_disk_rollback_and_offline(devices):
    c, s, g = opened(devices)
    g.events = [item(1, '一'), item(2, '二'), item(3, '三')]
    one = act(c, s, 'pull', limit=1)
    assert one['more'] and one['position'] == 2
    before = sql(c, 'progress')
    g.events[2]['body'] = '损坏'
    with pytest.raises(HTTPException):
        act(c, s, 'pull')
    assert sql(c, 'progress') == before and len(sql(c, 'event')) == 1
    g.events[2] = item(3, '三')
    with c.engine.begin() as db:
        db.exec_driver_sql("CREATE TRIGGER full_cursor BEFORE INSERT ON personal_progress BEGIN SELECT RAISE(ABORT,'full'); END")
    with pytest.raises(HTTPException) as disk:
        act(c, s, 'pull')
    assert disk.value.status_code == 507 and sql(c, 'progress') == before and len(sql(c, 'event')) == 1
    with c.engine.begin() as db:
        db.exec_driver_sql('DROP TRIGGER full_cursor')
    assert act(c, s, 'pull')['body'] == '三'
    write(c, s, '本机输入', 3, 'stage')
    g.epoch = 'b'
    replay = act(c, s, 'pull', limit=1)
    assert replay['more'] and replay['position'] == 2 and replay['body'] == '本机输入'
    assert replay['remote']['version'] == 3 and len(sql(c, 'event')) == 3
    g.events.append(item(4, '后续'))
    after = act(c, s, 'pull')
    assert after['position'] == 8 and after['status'] == 'conflict' and after['body'] == '本机输入'
    assert act(c, s, 'pull') == after and len(sql(c, 'event')) == 4
    c.shutdown()
    g.offline = True
    c = build(devices, g)
    resumed = login(c, action='resume')
    assert act(c, resumed)['body'] == '本机输入' and act(c, resumed)['remote']['body'] == '后续'
    g.offline = False
    other = choose(c, login(c, 'B'), 'manual')
    assert act(c, other)['body'] == '' and act(c, other)['position'] == 0
    with pytest.raises(HTTPException):
        act(c, resumed)


def test_scope_invalid_dates_revocation_and_terminal_rescue(devices):
    c, s, g = opened(devices)
    for day in ('2026-02-29', '2026-10-19', '20261020', '2026-1-2'):
        with pytest.raises(HTTPException):
            call(c, s, 'personal-read', date=day)
    for extra in ({'teacher':'B'}, {'limit':True}, {'limit':51}):
        with pytest.raises(HTTPException):
            act(c, s, 'pull', **extra)
    g.events = [item(1, '迟答')]
    g.revoke = True
    with pytest.raises(HTTPException) as denied:
        act(c, s, 'pull')
    assert denied.value.status_code == 403 and not sql(c, 'progress') and not sql(c, 'event')
    payload = dict(ticket=s['ticket'], body='', personal_only=True,
                   personal=dict(date=DAY, body='最后输入', plan_id=None, baseline=0))
    assert c.dispatch('rescue', payload) == {'protected':True}
    with pytest.raises(HTTPException):
        c.dispatch('rescue', payload)
    g.revoke = g.disabled = False
    fresh = login(c)
    assert act(c, fresh)['body'] == '最后输入' and POST not in g.calls


def test_legacy_site_no_capability(devices):
    c = build(devices, School())
    s = choose(c, login(c), 'manual')
    assert 'personal_schema' not in s
    with pytest.raises(HTTPException):
        act(c, s)
    assert not sql(c, 'job') and not sql(c, 'input')


@pytest.mark.parametrize('fault', ['order', 'baseline', 'identity', 'bool', 'missing', 'extra'])
def test_invalid_page_never_advances(devices, fault):
    c, s, g = opened(devices)
    row = item(2, '二')
    if fault == 'order':
        row['position'] = 2
    if fault == 'baseline':
        row['baseline'] = 0
    if fault == 'identity':
        row['date'] = s['identity']['date']
    if fault == 'bool':
        row['baseline'] = True
    if fault == 'missing':
        row.pop('body')
    if fault == 'extra':
        row['teacher'] = 'B'
    g.events = [item(1, '一'), row]
    with pytest.raises(HTTPException) as denied:
        act(c, s, 'pull')
    assert denied.value.status_code == 409 and not sql(c, 'progress') and not sql(c, 'event')


def test_restored_epoch_cannot_replace_tombstone(devices):
    c, s, g = opened(devices)
    g.events = [item(1, '历史'), item(2, None)]
    assert act(c, s, 'pull')['deleted']
    before = sql(c, 'progress')
    g.epoch = 'b'
    g.events = [item(1, '历史'), item(2, '不同历史')]
    with pytest.raises(HTTPException):
        act(c, s, 'pull')
    assert sql(c, 'progress') == before and act(c, s)['deleted']
    g.events = [item(1, '历史')]
    with pytest.raises(HTTPException):
        act(c, s, 'pull')
    assert sql(c, 'progress') == before and act(c, s)['deleted']


def test_expiry_during_delivery_keeps_unknown_and_prevents_read(devices):
    c, s, g = opened(devices)
    saved = write(c, s)
    request = g.request

    def late(path, data=None):
        result = request(path, data)
        if path == POST:
            g.now = s['verify_due_at']
        return result

    g.request = late
    with pytest.raises(HTTPException) as expired:
        act(c, s, 'upload', op_no=saved['op_no'])
    assert expired.value.status_code == 403
    assert sql(c, 'job')[0]._mapping['status'] == 'unknown'
    with pytest.raises(HTTPException):
        act(c, s)
    fresh = login(c)
    assert act(c, fresh)['status'] == 'confirmed' and g.calls.count(POST) == 1


def test_loopback_origin_ticket_and_database_separation(devices, tmp_path):
    from fastapi.testclient import TestClient
    from sqlalchemy import text
    from app.local.app import create_local_app

    c, s, g = opened(devices)
    origin = 'http://127.0.0.1:39127'
    token = 'isolated-personal-daily-session'
    app = create_local_app(port=39127, session_token=token, data_dir=tmp_path/'manual', protected_delivery=c)
    root = '/api/protected-copy/personal-'
    body = dict(ticket=s['ticket'], revision=s['revision'], date=DAY)
    try:
        with TestClient(app, base_url=origin) as page:
            assert page.post(root+'read', headers={'Origin':origin}, json=body).status_code == 401
            page.headers['X-App-Session'] = token
            assert page.post(root+'read', json=body).status_code == 403
            page.headers['Origin'] = origin
            assert page.post(root+'read', json=dict(body, ticket='other')).status_code == 403
            assert page.post(root+'read', json=dict(body, revision=0)).status_code == 409
            assert page.post(root+'read', json=body).json()['status'] == 'empty'
            saved = page.post(root+'save', json=dict(body, plan_id=None, baseline=0, body='保存'))
            assert saved.status_code == 200 and saved.json()['status'] == 'pending'
            assert POST not in g.calls and len(sql(c, 'job')) == 1
            assert page.get('/api/local/context').json()['status'] == 'uninitialized'
            with app.state.runtime.session() as db:
                assert db.scalar(text('SELECT count(*) FROM personal_job')) == 0
    finally:
        app.state.runtime.dispose()


def test_restored_pending_reconciles_by_operation_and_body_before_auto(devices):
    c, s, g = opened(devices, 'auto')
    saved = write(c, s, '独立备份')
    g.events = [item(1, '独立备份', saved['op_no'])]
    g.hide = True
    with pytest.raises(HTTPException):
        call(c, s, 'sync')
    assert not sql(c, 'progress') and act(c, s)['status'] == 'pending'
    g.hide = False
    call(c, s, 'sync')
    assert act(c, s)['status'] == 'confirmed' and POST not in g.calls
    assert 'personal/operations/'+saved['op_no'] in g.calls
    assert 'personal/daily/'+PLAN+'/versions/1' in g.calls
