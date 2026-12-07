const test = require("node:test");
const assert = require("node:assert");
const fs = require("fs");
const os = require("os");
const path = require("path");
const { makeAccounts } = require("./accounts");

const tempDir = () => fs.mkdtempSync(path.join(os.tmpdir(), "accounts-"));

test("a new account can log in with its password", () => {
    const accounts = makeAccounts(tempDir());
    const made = accounts.create("Ann@Example.com", "correct horse");
    const user = accounts.verify("ann@example.com", "correct horse");   // email is not case-sensitive
    assert.equal(user.id, made.id);
});

test("a wrong password, or an unknown email, is rejected", () => {
    const accounts = makeAccounts(tempDir());
    accounts.create("ann@example.com", "correct horse");
    assert.equal(accounts.verify("ann@example.com", "wrong password"), null);
    assert.equal(accounts.verify("bob@example.com", "correct horse"), null);
});

test("each account gets its own folder", () => {
    const accounts = makeAccounts(tempDir());
    const ann = accounts.create("ann@example.com", "password one");
    const bob = accounts.create("bob@example.com", "password two");
    assert.notEqual(ann.dataDir, bob.dataDir);
    assert.ok(fs.existsSync(ann.dataDir) && fs.existsSync(bob.dataDir));
});

test("the password is never stored in plain text", () => {
    const dir = tempDir();
    makeAccounts(dir).create("ann@example.com", "correct horse");
    const text = fs.readFileSync(path.join(dir, "accounts.json"), "utf8");
    assert.ok(!text.includes("correct horse"));
});

test("accounts survive a restart", () => {
    const dir = tempDir();
    const made = makeAccounts(dir).create("ann@example.com", "correct horse");
    const afterRestart = makeAccounts(dir);                              // a brand new instance
    assert.equal(afterRestart.verify("ann@example.com", "correct horse").id, made.id);
});

test("an email can only be used once", () => {
    const accounts = makeAccounts(tempDir());
    accounts.create("ann@example.com", "correct horse");
    assert.throws(() => accounts.create("ANN@example.com", "another one"), /already an account/);
});

test("bad emails and short passwords are refused", () => {
    const accounts = makeAccounts(tempDir());
    assert.throws(() => accounts.create("not-an-email", "correct horse"), /valid email/);
    assert.throws(() => accounts.create("ann@example.com", "short"), /8 characters/);
    assert.equal(accounts.count(), 0);
});

test("a damaged accounts file means no accounts, not a crash", () => {
    const dir = tempDir();
    fs.writeFileSync(path.join(dir, "accounts.json"), "{ not json");
    assert.equal(makeAccounts(dir).count(), 0);
});