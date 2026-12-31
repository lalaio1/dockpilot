import test from "node:test";
import assert from "node:assert/strict";

import {
  SECRET_MASK,
  clampNumber,
  clone,
  debounce,
  formatBytes,
  formatDate,
  hasPythonWhitespace,
  isSecretName,
  joinArgs,
  joinArgsFor,
  maskInspectData,
  maskSecretsInText,
  parseArgs,
  parseCommandsInput,
  parseDockerSize,
  parseJsonSafe,
  parsePortChips,
  pluralize,
  quoteArg,
  quoteArgPowerShell,
  safeInt,
  splitLines,
  splitList,
  truncateId,
} from "../../static/js/utils.js";

test("hasPythonWhitespace reconhece espaços do Python", () => {
  assert.equal(hasPythonWhitespace("app:1"), false);
  assert.equal(hasPythonWhitespace("app 1"), true);
  assert.equal(hasPythonWhitespace("app\t1"), true);
  assert.equal(hasPythonWhitespace("app\u00a01"), true);
  assert.equal(hasPythonWhitespace("app\u30001"), true);
  assert.equal(hasPythonWhitespace("\ufeffapp"), false);
  assert.equal(hasPythonWhitespace(null), false);
});

test("parseArgs respeita aspas, escapes e rejeita aspas abertas", () => {
  assert.deepEqual(parseArgs('docker run --name "meu app" alpine'), [
    "docker",
    "run",
    "--name",
    "meu app",
    "alpine",
  ]);
  assert.deepEqual(parseArgs("echo 'a b' c\\ d"), ["echo", "a b", "c d"]);
  assert.deepEqual(parseArgs('printf "linha\\\\n" ""'), ["printf", "linha\\n", ""]);
  assert.deepEqual(parseArgs('echo "a\\"b"'), ["echo", 'a"b']);
  assert.deepEqual(parseArgs("  "), []);
  assert.throws(() => parseArgs('echo "aberta'), /Aspas duplas não fechadas/);
  assert.throws(() => parseArgs("echo 'aberta"), /Aspas simples não fechadas/);
});

test("quoteArg e joinArgs citam argumentos no estilo POSIX", () => {
  assert.equal(quoteArg("simples"), "simples");
  assert.equal(quoteArg(""), '""');
  assert.equal(quoteArg("com espaço"), "'com espaço'");
  assert.equal(quoteArg("it's"), "'it'\\''s'");
  assert.equal(joinArgs(["docker", "run", "meu app"]), "docker run 'meu app'");
  assert.equal(joinArgs([]), "");
});

test("quoteArgPowerShell e joinArgsFor usam aspas simples duplicadas", () => {
  assert.equal(quoteArgPowerShell("C:\\app\\run"), "C:\\app\\run");
  assert.equal(quoteArgPowerShell("it's"), "'it''s'");
  assert.equal(quoteArgPowerShell(""), "''");
  assert.equal(
    joinArgsFor(["docker", "run", "meu app"], "windows"),
    "docker run 'meu app'"
  );
  assert.equal(joinArgsFor(["docker", "run", "meu app"]), "docker run 'meu app'");
});

test("parseCommandsInput ignora linhas vazias e comentários", () => {
  assert.deepEqual(
    parseCommandsInput("# preparar\nexport A=1\n\n  alias ll='ls -la'  \n# fim"),
    ["export A=1", "alias ll='ls -la'"]
  );
  assert.deepEqual(parseCommandsInput(""), []);
});

test("splitLines e splitList normalizam entradas", () => {
  assert.deepEqual(splitLines("um\n\n dois \r\ntres"), ["um", "dois", "tres"]);
  assert.deepEqual(splitList("a, b\nc,, d"), ["a", "b", "c", "d"]);
  assert.deepEqual(splitLines(null), []);
  assert.deepEqual(splitList(undefined), []);
});

test("formatDate lida com valores ausentes e inválidos", () => {
  assert.equal(formatDate(""), "—");
  assert.equal(formatDate(null), "—");
  assert.equal(formatDate("não é data"), "não é data");
  assert.match(formatDate("2026-12-31T12:00:00Z"), /\d{2}/);
});

test("parseDockerSize e formatBytes convertem unidades", () => {
  assert.equal(parseDockerSize(4096), 4096);
  assert.equal(parseDockerSize("1.5GB"), 1.5 * 1024 ** 3);
  assert.equal(parseDockerSize("512 kB"), 512 * 1024);
  assert.equal(parseDockerSize("10MiB"), 10 * 1024 ** 2);
  assert.equal(parseDockerSize("inválido"), 0);
  assert.equal(formatBytes(0), "0 B");
  assert.equal(formatBytes(1024), "1.0 KB");
  assert.equal(formatBytes(1024 ** 2), "1.0 MB");
  assert.equal(formatBytes(150 * 1024), "150 KB");
  assert.equal(formatBytes(-10), "0 B");
});

test("parsePortChips remove duplicatas e formata mapeamentos", () => {
  assert.deepEqual(
    parsePortChips("0.0.0.0:80->80/tcp, 0.0.0.0:80->80/tcp, 5432/tcp"),
    ["80 → 80/tcp", "5432/tcp"]
  );
  assert.deepEqual(parsePortChips(""), []);
  assert.deepEqual(parsePortChips(null), []);
});

test("truncateId remove prefixo sha256 e limita a 12 caracteres", () => {
  assert.equal(truncateId("sha256:abcdef0123456789"), "abcdef012345");
  assert.equal(truncateId("curto"), "curto");
  assert.equal(truncateId(null), "");
});

test("debounce adia chamadas e pode ser cancelado", async () => {
  let calls = 0;
  const fn = debounce((value) => {
    calls += 1;
    return value;
  }, 10);
  fn("a");
  fn("b");
  assert.equal(calls, 0);
  await new Promise((resolve) => setTimeout(resolve, 30));
  assert.equal(calls, 1);

  let canceladas = 0;
  const cancelavel = debounce(() => { canceladas += 1; }, 10);
  cancelavel();
  cancelavel.cancel();
  await new Promise((resolve) => setTimeout(resolve, 25));
  assert.equal(canceladas, 0);
});

test("clone, pluralize e clampNumber funcionam com entradas típicas", () => {
  const original = { a: [1, { b: 2 }] };
  const copia = clone(original);
  assert.deepEqual(copia, original);
  assert.notEqual(copia, original);
  assert.notEqual(copia.a, original.a);

  assert.equal(pluralize(1, "container", "containers"), "1 container");
  assert.equal(pluralize(2, "container", "containers"), "2 containers");
  assert.equal(clampNumber("5", 0, 10), 5);
  assert.equal(clampNumber(50, 0, 10), 10);
  assert.equal(clampNumber("x", 0, 10, 3), 3);
});

test("parseJsonSafe e safeInt tratam valores inválidos", () => {
  assert.deepEqual(parseJsonSafe('{"ok":true}'), { ok: true });
  assert.equal(parseJsonSafe("{quebrado"), null);
  assert.equal(safeInt("42"), 42);
  assert.equal(safeInt(3.9), 3);
  assert.equal(safeInt("", 7), 7);
  assert.equal(safeInt(null, 9), 9);
  assert.equal(safeInt("abc", 4), 4);
});

test("isSecretName e maskSecretsInText protegem segredos", () => {
  assert.equal(isSecretName("APP_PASSWORD"), true);
  assert.equal(isSecretName("api_token"), true);
  assert.equal(isSecretName("MY_KEY"), true);
  assert.equal(isSecretName("APP_ENV"), false);

  const masked = maskSecretsInText("TOKEN=abc123 APP_ENV=prod PASSWORD: \"senha\"");
  assert.equal(masked, `TOKEN=${SECRET_MASK} APP_ENV=prod PASSWORD: ${SECRET_MASK}`);
  assert.equal(maskSecretsInText("sem segredo"), "sem segredo");
});

test("maskInspectData mascara env e labels sem mutar a origem", () => {
  const data = {
    Labels: { app: "acme", DB_PASSWORD: "segredo" },
    Config: {
      Env: ["APP_ENV=prod", "SECRET_TOKEN=abc", "SEM_VALOR"],
      Labels: { "org.example.token": "xyz", "org.example.role": "api" },
    },
  };
  const masked = maskInspectData(data);
  assert.equal(masked.Labels.DB_PASSWORD, SECRET_MASK);
  assert.equal(masked.Labels.app, "acme");
  assert.deepEqual(masked.Config.Env, [
    "APP_ENV=prod",
    `SECRET_TOKEN=${SECRET_MASK}`,
    "SEM_VALOR",
  ]);
  assert.equal(masked.Config.Labels["org.example.token"], SECRET_MASK);
  assert.equal(masked.Config.Labels["org.example.role"], "api");
  assert.equal(data.Labels.DB_PASSWORD, "segredo");
  assert.equal(data.Config.Env[1], "SECRET_TOKEN=abc");
});

test("maskInspectData tolera entradas nulas ou não objeto", () => {
  assert.deepEqual(maskInspectData(null), {});
  assert.equal(maskInspectData("texto"), "texto");
});
