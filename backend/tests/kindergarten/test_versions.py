import secrets

from sqlalchemy import text

from app.kindergarten.security import digest, provision_device, provision_person
from test_recovery import client, garden, sign_in


def test_original_number_body_replay_and_isolation(garden):
    engine, app = garden
    password = secrets.token_urlsafe()
    with engine.begin() as conn:
        plan = provision_person(conn, "C", password, profile_id="PC")
        provision_person(conn, "D", password, site="S2", kindergarten="乙园", profile_id="PD")
        pairing = provision_device(conn, "W3")
    path = "/api/web/daily-plans/versions"
    with client(app) as page:
        auth = sign_in(page, "C", password, pairing)
        def save(op="O11", base=3, body="同一正文", **overrides):
            data = dict(identity=auth["identity"], plan_id=plan, key_version=1,
                        op_no=op, baseline=base, body=body, content_fp=digest(body))
            return page.post(path, json={**data, **overrides})

        assert save(content_fp="0"*64).status_code == 422
        assert save(identity={**auth["identity"], "editor_generation": 4}).status_code == 403
        assert save(base=4).status_code == 409
        # Lose the first answer and recover via GET only.
        assert save().status_code == 200
        receipt = page.get("/api/web/pending-operations/O11").json()
        assert receipt["result_version"] == 4 and "body" not in receipt
        assert save(body="另稿").status_code == 409
        assert save().json() == receipt
        assert save("O22", 4).json()["result_version"] == 5
        assert save().json() == receipt
        assert page.get("/api/web/pending-operations/O33").json() == {"status": "unknown"}
        for v, op in ((4, "O11"), (5, "O22")):
            result = page.get(f"/api/web/daily-plans/{plan}/versions/{v}").json()
            assert result["op_no"] == op and result["body"] == "同一正文"
            assert result["baseline"] == v-1 and result["content_fp"] == digest(result["body"])
        sign_in(page, "D", password)
        assert page.get(f"/api/web/daily-plans/{plan}/versions/4").status_code == 403
        assert page.get("/api/web/pending-operations/O11").json() == {"status": "unknown"}
        assert save().status_code == 403
    with engine.connect() as conn:
        assert conn.scalar(text("SELECT count(*) FROM kg_version WHERE plan_id=:p"),
                           {"p": plan}) == 5
