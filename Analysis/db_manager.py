import json
import sqlite3
from dataclasses import asdict
from uuid import uuid4


class DBManager:
    def __init__(self, path, config):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(path)
        self.run_id = uuid4().hex
        self.connection.executescript("""
            CREATE TABLE IF NOT EXISTS runs (
              run_id TEXT PRIMARY KEY, config TEXT, duration REAL, status TEXT);
            CREATE TABLE IF NOT EXISTS events (
              id INTEGER PRIMARY KEY, run_id TEXT, time REAL, event TEXT,
              lot_id TEXT, eqp_id TEXT, step INTEGER, value REAL, detail TEXT);
            CREATE INDEX IF NOT EXISTS events_run_event ON events(run_id,event);
            CREATE TABLE IF NOT EXISTS lots (
              run_id TEXT, lot_id TEXT, product TEXT, wafers INTEGER, priority INTEGER,
              release REAL, due REAL, completed REAL, PRIMARY KEY(run_id,lot_id));
            CREATE TABLE IF NOT EXISTS equipment_states (
              run_id TEXT, eqp_id TEXT, toolgroup TEXT, state TEXT, start REAL, end REAL);
            CREATE INDEX IF NOT EXISTS state_run ON equipment_states(run_id);
            CREATE TABLE IF NOT EXISTS equipment (
              run_id TEXT, eqp_id TEXT, toolgroup TEXT, x REAL, y REAL, bay INTEGER);
        """)
        self.connection.execute("INSERT INTO runs VALUES (?,?,?,?)",
            (self.run_id, json.dumps(asdict(config), default=str), config.duration, "running"))
        self.connection.commit()

    def write(self, events, states, lots):
        with self.connection:
            self.connection.executemany("INSERT INTO events(run_id,time,event,lot_id,eqp_id,step,value,detail) VALUES (?,?,?,?,?,?,?,?)", events)
            self.connection.executemany("INSERT INTO equipment_states VALUES (?,?,?,?,?,?)", states)
            self.connection.executemany("INSERT INTO lots VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(run_id,lot_id) DO UPDATE SET completed=excluded.completed", lots)

    def finish(self, status="complete", duration=None):
        with self.connection:
            self.connection.execute("UPDATE runs SET status=? WHERE run_id=?", (status, self.run_id))
            if duration is not None:
                self.connection.execute("UPDATE runs SET duration=? WHERE run_id=?", (duration, self.run_id))

    def close(self):
        self.connection.close()
