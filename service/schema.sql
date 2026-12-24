-- 每个练习空间各有两份 SQLite 文件，模拟财务端的 orders 由 storage.Finance 建立。
CREATE TABLE settings(scenario TEXT NOT NULL);
CREATE TABLE files(
    id TEXT PRIMARY KEY, owner TEXT NOT NULL, part TEXT NOT NULL,
    sha TEXT NOT NULL, content BLOB NOT NULL, UNIQUE(owner,part,sha)
);
CREATE TABLE tasks(
    id INTEGER PRIMARY KEY, owner TEXT NOT NULL, invoice TEXT NOT NULL REFERENCES files(id),
    folio TEXT REFERENCES files(id), revision INTEGER NOT NULL, phase TEXT NOT NULL,
    summary TEXT NOT NULL
);
CREATE TABLE drafts(
    task INTEGER REFERENCES tasks(id), version INTEGER NOT NULL, snap TEXT NOT NULL,
    PRIMARY KEY(task,version)
);
CREATE TABLE runs(
    client_id TEXT PRIMARY KEY, owner TEXT NOT NULL, request TEXT NOT NULL, response TEXT NOT NULL
);
CREATE TABLE actions(
    request_id TEXT PRIMARY KEY, org TEXT NOT NULL, kind TEXT NOT NULL, number TEXT NOT NULL,
    task INTEGER NOT NULL UNIQUE, version INTEGER NOT NULL, snap TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('SUBMITTING','RECONCILING','SUBMITTED')),
    receipt TEXT, FOREIGN KEY(task,version) REFERENCES drafts(task,version),
    UNIQUE(org,kind,number), CHECK((status='SUBMITTED')=(receipt IS NOT NULL))
);
CREATE TABLE events(
    seq INTEGER PRIMARY KEY, task INTEGER, step TEXT NOT NULL, detail TEXT NOT NULL,
    created TEXT NOT NULL DEFAULT(strftime('%Y-%m-%d %H:%M:%f','now'))
);
