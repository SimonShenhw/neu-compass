// What the five mutation suites share (mutations.mjs, programs-, search-, landing- and draft-mutations.mjs): the copy
// of web/ their mutants run in, the baseline, each mutant's run and verdict, and the evidence under artifacts/.
//
// `node scripts/<suite>.mjs` runs a whole suite; with IDs after it (S22 S32), only those mutants. A suite is a list of
// cases:
//   id, label  what the output calls it
//   file       the file it changes, from web/
//   changes    [from, to] pairs, made in order; each `from` must be in the file exactly once at its turn
//   test       the test file it runs
//   expected   part of the full name of the test that must fail, with a space, not " > ", after a describe block; if
//              the title has a " > " of its own, a part without it (mutation-check.mjs cannot tell the two apart)
//   mode       for a mutant that tsc must refuse, 'types' or 'expect-error' (typeVerdict below); it has no `test`, and
//              `expected` is the file tsc must report, from web/
// mutation-check.mjs imports the same lists, so a suite runs only as the script Node was given: `import.meta.main` is
// false when it is imported (and undefined before Node 24.2, where a suite runs rather than silently do nothing).
//
// A mutant is killed only when Vitest fails and one of the failed tests is the named one in the named file, whatever
// failed it (an assertion, a missing element, a thrown error). A test or a run that timed out, or a test file that did
// not load, kills nothing: on a busy machine a test can run out of time whatever the mutant does.
import { spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import {
  copyFileSync,
  existsSync,
  lstatSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  readdirSync,
  realpathSync,
  rmSync,
  symlinkSync,
  unlinkSync,
  writeFileSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, relative } from 'node:path';
import { stripVTControlCharacters } from 'node:util';

const web = process.cwd();
if (
  JSON.parse(readFileSync(join(web, 'package.json'), 'utf8')).name !==
  'neu-compass-web'
)
  throw new Error('Run from web/');
export const vitest = join(web, 'node_modules/vitest/vitest.mjs');
const tsc = join(web, 'node_modules/typescript/bin/tsc');

// The copy is web/ as it is, but for what builds and runs leave there (.gitignore) and .env files, which are this
// machine's own. It is not a list of the files the tests read: each suite had such a list, and all five stopped at
// their baselines once vite.config.ts read deploy/ and contracts.test.ts tools/e2e/ (R6, R7). An entry missing below
// only makes the copy larger.
const LEFT_OUT = [
  'dist',
  'dist-dev-api',
  'coverage',
  '.vite',
  'artifacts',
  'tools/e2e/.browsers',
  'tools/e2e/test-results',
  'tools/e2e/playwright-report',
];
// The files to copy and the node_modules to link, from web/, with / between names.
function project() {
  const files = [];
  const installed = [];
  function walk(directory) {
    for (const entry of readdirSync(join(web, directory), {
      withFileTypes: true,
    })) {
      const path = directory + entry.name;
      if (entry.name === 'node_modules') installed.push(path);
      else if (LEFT_OUT.includes(path) || entry.name.startsWith('.env'))
        continue;
      else if (entry.isDirectory()) walk(`${path}/`);
      else files.push(path);
    }
  }
  walk('');
  return { files, installed };
}

// What Vitest reports for a test that ran out of time, itself or one of its hooks.
const TIMED_OUT = /^Error: (Test|Hook) timed out in \d+ms/;

const sha256 = (data) => createHash('sha256').update(data).digest('hex');
// The working tree must be the same after a run as before it. Markdown may change: no test reads it, and the documents
// are often written while a suite runs.
const hashes = () =>
  Object.fromEntries(
    project()
      .files.filter((file) => !file.endsWith('.md'))
      .map((file) => [file, sha256(readFileSync(join(web, file)))]),
  );

// The copy goes when the process exits, after the run or an error. Its node_modules links go first, so removing it
// never reaches what they point to; if one cannot be removed, the copy stays. There is no signal handler: the run is
// synchronous, so one would only run after the last mutant, and Ctrl+C would no longer stop the run. A run stopped from
// outside (Ctrl+C, a killed process, a restart) leaves its copy: remove the links in it first (R4c).
function makeCopy(suite) {
  const { files, installed } = project();
  // Windows TEMP can use an 8.3 alias; Vite needs canonical paths for module IDs.
  const copy = mkdtempSync(
    join(realpathSync.native(tmpdir()), `neu-${suite}-`),
  );
  const links = installed.map((path) => join(copy, path));
  process.on('exit', () => {
    for (const link of links)
      if (lstatSync(link, { throwIfNoEntry: false })?.isSymbolicLink())
        try {
          unlinkSync(link);
        } catch {
          // The next link is still tried; the check below keeps the copy and says where it is.
        }
    if (links.some((link) => existsSync(link)))
      console.error(`Copy kept, a link is still there: ${copy}`);
    else rmSync(copy, { recursive: true, force: true });
  });
  for (const file of files) {
    mkdirSync(dirname(join(copy, file)), { recursive: true });
    copyFileSync(join(web, file), join(copy, file));
  }
  installed.forEach((path, i) => {
    // node_modules can be all a folder holds: git leaves it behind on a branch that does not have that tool.
    mkdirSync(dirname(links[i]), { recursive: true });
    symlinkSync(
      join(web, path),
      links[i],
      process.platform === 'win32' ? 'junction' : 'dir',
    );
  });
  return copy;
}

function mutate(text, c) {
  for (const [from, to] of c.changes) {
    const found = text.split(from).length - 1;
    if (found !== 1)
      throw new Error(`its anchor is in ${c.file} ${found} times, not once`);
    text = text.replace(from, () => to);
  }
  return text;
}
// What no longer fits, a line for each problem. staleCases: an anchor that is gone or no longer unique, a type test
// that is gone, or an ID used twice (the second run would read the first one's report). staleNames: a name that no
// test of the file has (`tests`, the file and full name of each).
export const staleCases = (cases) =>
  cases.flatMap((c, i) => {
    const problems = [];
    if (cases.findIndex((other) => other.id === c.id) !== i)
      problems.push('its ID is used twice');
    if (c.mode && !existsSync(join(web, c.expected)))
      problems.push(`there is no ${c.expected}`);
    try {
      mutate(readFileSync(join(web, c.file), 'utf8'), c);
    } catch (error) {
      problems.push(error.message);
    }
    return problems.map((problem) => `${c.id} (${c.label}): ${problem}`);
  });
export const staleNames = (cases, tests) =>
  cases
    .filter(
      (c) =>
        !c.mode &&
        !tests.some((t) => t.file === c.test && t.name.includes(c.expected)),
    )
    .map((c) => `${c.id} (${c.label}): no test in ${c.test} has its name`);
export const testFiles = (cases) => [
  ...new Set(cases.filter((c) => !c.mode).map((c) => c.test)),
];
export const fromWeb = (path, root = web) =>
  relative(root, path).replaceAll('\\', '/');

// A type mutant's verdict, from tsc's output. 'types': the field of a hand-written type no longer agrees with the
// generated one, which its type test reports by the field's name. 'expect-error': the type now lets through what its
// type test marks @ts-expect-error, and nothing else fails to compile.
function typeVerdict(c, text) {
  const errors = text
    .replaceAll('\\', '/')
    .split('\n')
    .filter((line) => line.includes(': error TS'));
  const named = errors.filter((line) => line.includes(c.expected));
  if (c.mode === 'expect-error')
    return errors.length === 1 && named[0]?.includes('error TS2578') === true;
  const field = c.changes[0][0].split(':')[0];
  return (
    named.some((line) => line.includes('error TS2349')) &&
    text.includes(`ExpectNever<"${field}">`)
  );
}

export function runSuite(suite, allCases) {
  const ids = process.argv.slice(2);
  // Everything that stops a suite stops it before its first mutant, and says all there is to mend at once.
  function stop(reason, lines = []) {
    console.error([`No mutant ran. ${reason}`, ...lines].join('\n  '));
    process.exit(1);
  }
  const unknown = ids.filter((id) => !allCases.some((c) => c.id === id));
  if (unknown.length) stop('The suite has no such mutant:', unknown);
  const cases = ids.length
    ? allCases.filter((c) => ids.includes(c.id))
    : allCases;
  if (!cases.length) stop('The suite has none.');
  const misfits = staleCases(cases);
  if (misfits.length) stop('These no longer fit the code:', misfits);

  const before = hashes();
  mkdirSync(join(web, 'artifacts'), { recursive: true });
  const time = new Date().toISOString().replaceAll(/[:.]/g, '-');
  const output = mkdtempSync(join(web, 'artifacts', `${suite}-${time}-`));
  console.info(`Evidence: ${output}`);
  const copy = makeCopy(suite);
  function run(name, args, timeout = 45_000) {
    const result = spawnSync(process.execPath, args, {
      cwd: copy,
      encoding: 'utf8',
      timeout,
      maxBuffer: 8 * 1024 * 1024,
      windowsHide: true,
    });
    const text = stripVTControlCharacters(
      (result.stdout ?? '') +
        (result.stderr ?? '') +
        (result.error?.message ?? ''),
    );
    writeFileSync(join(output, `${name}.log`), text);
    return { status: result.status, error: result.error, text };
  }
  const typeCheck = (name) =>
    run(name, [tsc, '--noEmit', '--pretty', 'false'], 120_000);
  // Each test's file and full name, whether it failed and whether it ran out of time: none for a run that stopped
  // before it wrote its report.
  function test(name, args, timeout) {
    const report = join(output, `${name}.json`);
    const result = run(
      name,
      [vitest, 'run', ...args, '--reporter=json', '--outputFile', report],
      timeout,
    );
    let files = [];
    try {
      files = JSON.parse(readFileSync(report, 'utf8')).testResults;
    } catch {
      // The run's status says it failed, and its log why.
    }
    const tests = files.flatMap((file) =>
      file.assertionResults.map((t) => ({
        file: fromWeb(file.name, copy),
        name: t.fullName,
        failed: t.status === 'failed',
        timedOut: t.failureMessages.some((m) => TIMED_OUT.test(m)),
      })),
    );
    return { ...result, tests };
  }

  // The baseline is what the verdicts rest on: the unchanged copy compiles, and the test files the mutants name pass
  // in it. A test that no mutant names cannot stop a suite.
  const types = typeCheck('baseline-types');
  if (types.status !== 0)
    stop('The unchanged copy does not compile:', types.text.split('\n', 5));
  const files = testFiles(cases);
  if (files.length) {
    const baseline = test('baseline-tests', files, 300_000);
    const failed = baseline.tests.filter((t) => t.failed);
    if (baseline.status !== 0)
      stop(
        `The unchanged copy does not pass (${output}):`,
        failed.length
          ? failed.map((t) => `${t.file}: ${t.name}`)
          : baseline.text.trim().split('\n', 5),
      );
    const stale = staleNames(cases, baseline.tests);
    if (stale.length) stop('These no longer fit the tests:', stale);
  }

  const results = [];
  for (const c of cases) {
    const file = join(copy, c.file);
    const original = readFileSync(file, 'utf8');
    const changed = mutate(original, c);
    writeFileSync(file, changed);
    let result;
    let caught = [];
    let failures;
    let killed;
    try {
      if (c.mode) {
        result = typeCheck(c.id);
        killed = result.status === 2 && typeVerdict(c, result.text);
      } else {
        const name = c.expected.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
        result = test(c.id, [c.test, `--testNamePattern=${name}`]);
        failures = result.tests.filter((t) => t.failed).map((t) => t.name);
        // Vitest runs every file whose path has c.test in it.
        caught = result.tests.filter(
          (t) => t.failed && t.file === c.test && t.name.includes(c.expected),
        );
        killed =
          !result.error &&
          result.status === 1 &&
          caught.some((t) => !t.timedOut);
      }
    } finally {
      writeFileSync(file, original);
    }
    results.push({
      ...c,
      killed,
      exitCode: result.status,
      failures,
      mutatedSha256: sha256(changed),
    });
    const why = result.error
      ? `stopped: ${result.error.code}`
      : result.status === 0
        ? 'nothing failed'
        : caught.length
          ? `its test only timed out, see ${c.id}.log`
          : `failed otherwise, see ${c.id}.log`;
    console.info(
      `${c.id} ${killed ? 'KILLED' : 'UNRESOLVED'}: ${c.label}` +
        (killed ? '' : ` (${why})`),
    );
  }

  const after = hashes();
  const changedFiles = [
    ...new Set([...Object.keys(before), ...Object.keys(after)]),
  ].filter((file) => before[file] !== after[file]);
  writeFileSync(
    join(output, 'summary.json'),
    JSON.stringify(
      { suite, baseline: 'passed', source: before, changedFiles, results },
      null,
      2,
    ),
  );
  const survivors = results.filter((r) => !r.killed).map((r) => r.id);
  console.info(
    `${results.length - survivors.length}/${results.length} killed` +
      (ids.length ? ` (${allCases.length} in the suite)` : '') +
      (survivors.length ? `; not killed: ${survivors.join(', ')}` : ''),
  );
  if (changedFiles.length)
    console.error(`Changed during the run: ${changedFiles.join(', ')}`);
  if (survivors.length || changedFiles.length) process.exitCode = 1;
}
