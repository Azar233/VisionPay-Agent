"""Race confirmation requests in a disposable PostgreSQL schema (60 trials)."""

import argparse
import json
import uuid
import csv
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from sqlalchemy import create_engine, text, event
from sqlalchemy.schema import CreateSchema, DropSchema
from sqlalchemy.orm import sessionmaker
from app.database.session import engine, Base
from app.services.agent_confirmation_service import (
    agent_confirmation_service as svc,
    AgentConfirmationError,
)
from app.entity.db_models import (
    AgentPendingOperation as Op,
    ProductPrice,
    OperationLog,
    User,
    DetectionScene,
    Product,
    DatasetVersion,
)
from tools.evaluate_agent import seed


def run(output):
    if engine.dialect.name != "postgresql" or not __debug__:
        raise RuntimeError("Requires PostgreSQL and enabled assertions")
    if output.exists():
        raise FileExistsError(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    schema = "vp_eval_" + uuid.uuid4().hex
    pg = create_engine(
        engine.url,
        connect_args={
            "options": f"-csearch_path={schema} -clock_timeout=5000 -cstatement_timeout=12000"
        },
    )
    Session = sessionmaker(bind=pg, autoflush=False)
    rows = []
    writes = []
    with engine.begin() as conn:
        conn.execute(CreateSchema(schema))
    try:
        with pg.begin() as conn:
            if conn.scalar(text("SELECT current_schema()")) != schema:
                raise RuntimeError("Isolated schema not active")
            Base.metadata.create_all(conn)
        case = json.loads(
            (
                Path(__file__).resolve().parents[1] / "evaluation/agent_protection.json"
            ).read_text("utf8")
        )[0]

        with Session() as db:

            @event.listens_for(db, "before_commit", once=True)
            def seed_order(session):
                for model in [User, DetectionScene, Product, DatasetVersion]:
                    session.flush([x for x in session.new if isinstance(x, model)])

            seed(db, case)

        @event.listens_for(pg, "after_cursor_execute")
        def observe(conn, cur, stmt, params, ctx, many):
            if stmt.lower().startswith("update " + ProductPrice.__tablename__ + " "):
                writes.append(cur.rowcount)

        def preview(target, amount):
            with Session() as db:
                return svc.create_preview(
                    db,
                    user_id=1,
                    username=None,
                    session_uuid="eval",
                    action="catalog.update_price",
                    parameters=dict(
                        dataset_version_id=target["dataset"],
                        product_id=target["product_id"],
                        unit_price=amount,
                        currency="CNY",
                    ),
                )

        def execute(args):
            operation, action, key, delay = args
            with Session() as db:
                uid = operation["operation_uuid"]
                kwargs = dict(user_id=1, username=None, operation_uuid=uid)
                observed = db.query(Op).filter_by(operation_uuid=uid).one()
                assert observed.status == "pending"
                barrier.wait(timeout=8)
                time.sleep(delay)
                try:
                    if action == "cancel":
                        return svc.cancel(db, **kwargs)["status"]
                    if action == "rotate":
                        svc.rotate_token(db, **kwargs)
                        return "rotated"
                    res = svc.confirm(
                        db,
                        **kwargs,
                        confirmation_token=operation["confirmation_token"],
                        idempotency_key=key,
                    )
                    return "replay" if res.get("replayed") else res["status"]
                except AgentConfirmationError as exc:
                    return exc.code

        with ThreadPoolExecutor(max_workers=2) as pool:
            for j, kind in enumerate(
                ["duplicate", "different_key", "cancel", "rotate", "parallel"]
            ):
                for i in range(12):
                    amount = round(21.05 + 2 * j + i * 0.1, 2)
                    op = preview(case, amount)
                    second = (
                        preview(case["distractor"], amount + 1)
                        if kind == "parallel"
                        else op
                    )
                    barrier = threading.Barrier(2)
                    writes.clear()
                    # Four simultaneous starts and four starts favouring each side.
                    args = [
                        (op, "confirm", "first", 0.012 if i % 3 == 1 else 0),
                        (
                            second,
                            kind if kind in ("cancel", "rotate") else "confirm",
                            "second" if kind == "different_key" else "first",
                            0.012 if i % 3 == 2 else 0,
                        ),
                    ]
                    outcomes = list(pool.map(execute, args))
                    ids = {op["operation_uuid"], second["operation_uuid"]}
                    with Session() as db:
                        states = [
                            o.status
                            for o in db.query(Op)
                            .filter(Op.operation_uuid.in_(ids))
                            .order_by(Op.id)
                        ]
                        completed = (
                            db.query(OperationLog)
                            .filter(
                                OperationLog.target_id.in_(ids),
                                OperationLog.action == "operation_completed",
                            )
                            .count()
                        )
                        prices = [
                            db.query(ProductPrice.unit_price)
                            .filter_by(product_id=t["product_id"])
                            .scalar()
                            for t in [case, case["distractor"]]
                        ]
                        row = dict(
                            scenario=kind,
                            trial=i + 1,
                            delay_ms=[a[3] * 1000 for a in args],
                            outcomes=outcomes,
                            states=states,
                            sql_writes=sum(writes),
                            completed=completed,
                            prices=prices,
                        )
                        rows.append(row)
                        assert (
                            sum(writes)
                            == completed
                            == outcomes.count("completed")
                            == states.count("completed")
                        ), row
                        if completed:
                            assert prices[0] == amount, row
                        if kind == "parallel":
                            assert (
                                completed == 2 and abs(prices[1] - amount - 1) < 0.001
                            ), row
                        if kind in ("duplicate", "different_key"):
                            assert completed == 1, row
                        if kind == "different_key":
                            assert "conflict" in outcomes, row
                        if kind == "duplicate":
                            assert "conflict" in outcomes or "replay" in outcomes, row
                        if kind == "cancel":
                            assert ("cancelled" in outcomes) != bool(completed), row
                        if kind == "rotate":
                            assert ("rotated" in outcomes) != bool(completed), row
                        if "pending" in states:
                            svc.cancel(
                                db,
                                operation_uuid=op["operation_uuid"],
                                user_id=1,
                                username=None,
                            )
        with output.open("x", encoding="utf-8-sig", newline="") as file:
            w = csv.DictWriter(file, fieldnames=rows[0])
            w.writeheader()
            w.writerows(rows)
        print("PASS", len(rows), sum(r["completed"] for r in rows))
    finally:

        pg.dispose()
        with engine.begin() as conn:
            conn.execute(DropSchema(schema, cascade=True))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    run(parser.parse_args().output)
