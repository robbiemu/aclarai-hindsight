"""Loopback-only harness. Never accepts an external database or service URL."""

import hashlib
import http.client
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import closing, contextmanager
from pathlib import Path

from aclarai_contracts import Scope


class Disposable:
    scope = Scope("hindsight", "research", ("trial",))

    def __init__(self, root):
        self.root = root
        self.env = {
            "PATH": os.defpath,
            "HOME": str(root),
            "TMPDIR": str(root),
            "HF_HUB_OFFLINE": "1",
            "LITELLM_LOCAL_MODEL_COST_MAP": "True",
            "HINDSIGHT_API_LLM_PROVIDER": "mock",
            "HINDSIGHT_API_EMBEDDINGS_PROVIDER": "tei",
            "HINDSIGHT_API_EMBEDDINGS_TEI_URL": "http://127.0.0.1:1",
            "HINDSIGHT_API_RERANKER_PROVIDER": "rrf",
            "HINDSIGHT_API_WORKER_ENABLED": "false",
            "HINDSIGHT_API_MCP_ENABLED": "false",
            "HINDSIGHT_API_TENANT_EXTENSION": "disposable_server:SyntheticTenant",
            "HINDSIGHT_API_HTTP_EXTENSION": "aclarai_hindsight_server:Relationships",
            "HINDSIGHT_API_HTTP_GRANTS": str(root / "grants.json"),
        }
        self.env["OWNER"] = secrets.token_hex(24)
        grants = []
        for key in ("READ", "WRITE", "NARROW"):
            secret = self.env[key] = secrets.token_hex(24)
            grants.append(
                {
                    "sha256": hashlib.sha256(secret.encode()).hexdigest(),
                    "bank": "research",
                    "schema": "public",
                    "tags": ["trial"],
                    "write": key == "WRITE",
                }
            )
            path = root / key
            path.write_text(secret)
            path.chmod(0o600)
        (root / "grants.json").write_text(json.dumps(grants))

    def run(self, action):
        return subprocess.Popen(
            [
                sys.executable,
                str(Path(__file__).with_name("disposable_server.py").resolve()),
                action,
            ],
            env=self.env,
            cwd=self.root,
            stdout=self.log,
            stderr=self.log,
        )

    def admin(self, action):
        assert action in ("backup", "restore", "migrate")
        assert self.run(action).wait(timeout=120) == 0

    def wait(self, process):
        for _ in range(600):
            if process.poll() is not None:
                break
            if (self.root / "port").is_file():
                port = int((self.root / "port").read_text())
                self.config = {
                    "base_url": f"http://127.0.0.1:{port}",
                    "token_file": str(self.root / "READ"),
                }
                try:
                    with closing(
                        http.client.HTTPConnection("127.0.0.1", port, timeout=2)
                    ) as client:
                        client.request("GET", "/health")
                        if client.getresponse().status == 200:
                            return
                except OSError:
                    pass
            time.sleep(0.2)
        raise RuntimeError("Isolated Hindsight failed to start")

    @property
    def provider(self):
        from aclarai_hindsight import HindsightProvider

        return HindsightProvider(
            self.scope, extension=True, recall=True, batch_size=2, **self.config
        )

    @property
    def writer(self):
        from aclarai_hindsight import RelationshipWriter

        return RelationshipWriter(
            self.scope,
            base_url=self.config["base_url"],
            token_file=str(self.root / "WRITE"),
        )

    def sql(self, statement, *params):
        import psycopg2

        with (
            closing(psycopg2.connect(self.env["HINDSIGHT_API_DATABASE_URL"])) as db,
            db,
            db.cursor() as cur,
        ):
            cur.execute(statement, params)
            if cur.description:
                return cur.fetchall()

    def put(self, source_id, text, conditions="", *, tags=("trial",), sources=()):
        unit = str(uuid.uuid4())
        self.sql(
            """INSERT INTO documents (id,bank_id,original_text,tags) VALUES (%s,'research',%s,%s)
                    ON CONFLICT DO NOTHING""",
            source_id,
            text,
            list(tags),
        )
        self.sql(
            """INSERT INTO memory_units
            (id,bank_id,document_id,text,context,event_date,mentioned_at,tags,embedding,fact_type,source_memory_ids)
            VALUES (%s,'research',%s,%s,%s,now(),now(),%s,%s,%s,%s::uuid[])""",
            unit,
            source_id,
            text,
            conditions,
            list(tags),
            [1.0] * 384,
            "observation" if sources else "world",
            list(sources) or None,
        )
        return self.provider.detail(unit)

    def mutate(self, method, path="", body=None):
        headers = {
            "Authorization": "Bearer " + self.env["OWNER"],
            "Content-Type": "application/json",
        }
        port = int((self.root / "port").read_text())
        with closing(
            http.client.HTTPConnection("127.0.0.1", port, timeout=15)
        ) as client:
            client.request(
                method, "/v1/default/banks/research" + path, json.dumps(body), headers
            )
            response = client.getresponse()
            assert response.status == 200, response.status
            return json.loads(response.read())

    def publish(
        self,
        item,
        *,
        name="Retry methods",
        purpose="topic",
        body="Retries maintained continuity in this limited trial.",
    ):
        response = json.dumps(
            {
                "text": body,
                "based_on": {
                    item.metadata["hindsight"]["type"]: [
                        {
                            "id": item.ref.unit_id,
                            "text": item.text,
                            "context": item.conditions,
                        }
                    ]
                },
            }
        )
        self.sql(
            """INSERT INTO mental_models
            (id,bank_id,name,tags,source_query,content,reflect_response,last_refreshed_at,last_memory_seen_at)
            VALUES ('model1','research',%s,ARRAY['trial',%s],'Synthesize',%s,%s::jsonb,now(),now())
            ON CONFLICT (bank_id,id) DO UPDATE SET content=excluded.content,
            reflect_response=excluded.reflect_response, last_refreshed_at=now(), last_memory_seen_at=now(),
            last_refresh_failed_at=NULL,name=excluded.name,tags=excluded.tags""",
            name,
            "type:" + purpose,
            body,
            response,
        )
        self.sql(
            """INSERT INTO knowledge_pages (id,bank_id,kind,name,mental_model_id)
            VALUES ('page1','research','page',%s,'model1')
            ON CONFLICT (id) DO UPDATE SET name=excluded.name""",
            name,
        )
        self.sql(
            """INSERT INTO async_operations
            (bank_id,operation_type,result_metadata,status,created_at,completed_at)
            VALUES ('research','refresh_mental_model',%s::jsonb,'completed',now()-interval '1 second',now())""",
            json.dumps({"mental_model_id": "model1", "outcome": "content_written"}),
        )

    def delete(self, unit_id):
        self.sql("DELETE FROM memory_units WHERE id=%s AND bank_id='research'", unit_id)


@contextmanager
def disposable(*, screening=False):
    from pg0 import Pg0

    with tempfile.TemporaryDirectory(prefix="hs-") as temp:
        root = Path(temp).resolve()
        instance = Disposable(root)
        if screening:
            from aclarai_hindsight.sources import fingerprint

            policy = {
                "schema": 1,
                "bank": "research",
                "projects": {"desk": ["trial"]},
                "profiles": [
                    {
                        "machine": "desk",
                        "profile": "default",
                        "user": "tester",
                        "import": "allowed",
                    }
                ],
            }
            instance.policy = fingerprint(policy)
            instance.env.update(
                HINDSIGHT_API_MEMORIES_EXTENSION="aclarai_hindsight_server:ScreeningStore",
                HINDSIGHT_API_HTTP_EXTENSION="aclarai_hindsight_server:Screening",
                HINDSIGHT_API_HTTP_POLICY=str(root / "policy.json"),
                SCREEN=secrets.token_hex(24),
            )
            (root / "SCREEN").write_text(instance.env["SCREEN"])
            (root / "policy.json").write_text(json.dumps(policy))
            grants = [
                {
                    "bank": "research",
                    "schema": "public",
                    "policy_sha256": instance.policy,
                    "read": "screened",
                    "sha256": hashlib.sha256(instance.env[role].encode()).hexdigest(),
                }
                for role in ("SCREEN", "NARROW", "READ")
            ]
            (root / "grants.json").write_text(json.dumps(grants))
            for name in ("policy.json", "SCREEN", "grants.json"):
                (root / name).chmod(0o600)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        pg = Pg0(
            port=port,
            name="test-" + secrets.token_hex(8),
            password=secrets.token_hex(24),
            data_dir=str(root / "data"),
            config={"listen_addresses": "127.0.0.1"},
        )
        # pg0 keeps instance metadata in HOME as well as the explicit data directory.
        from unittest.mock import patch

        with patch.dict(os.environ, instance.env, clear=True):
            info = pg.start()
        try:
            assert info.running and Path(info.data_dir).is_relative_to(root)
            instance.env["HINDSIGHT_API_DATABASE_URL"] = info.uri
            with open(root / "log", "wb") as instance.log:
                proc = instance.run("serve")
                try:
                    instance.wait(proc)
                    instance.sql(
                        "INSERT INTO banks (bank_id) VALUES ('research'), ('other')"
                    )
                    yield instance
                finally:
                    if proc.poll() is None:
                        proc.terminate()
                        proc.wait(timeout=30)
        except Exception:
            # Surface startup diagnostics without printing synthetic tokens or URL.
            log = (root / "log").read_text() if (root / "log").is_file() else ""
            for value in (*instance.env.values(), pg.password):
                if len(value) > 12:
                    log = log.replace(value, "<redacted>")
            print(log[-3000:], file=sys.stderr)
            raise
        finally:
            with patch.dict(os.environ, instance.env, clear=True):
                pg.stop()
