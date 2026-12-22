// Whether the mutation suites still fit the code, in seconds: each mutant's anchor is once in the file it changes, and
// the test it names is one Vitest collects (for a type mutant, the file of the type test is there). Nothing is changed,
// and neither a test nor a mutant runs.
import { spawnSync } from 'node:child_process';
import { readdirSync } from 'node:fs';
import { availableParallelism } from 'node:os';
import {
  fromWeb,
  staleCases,
  staleNames,
  testFiles,
  vitest,
} from './mutation-runner.mjs';

// Without import.meta.main a suite cannot tell that it is imported here, and would run.
if (import.meta.main === undefined) {
  console.error('This check needs Node 24.2 or later.');
  process.exit(1);
}
const suites = readdirSync(import.meta.dirname).filter((name) =>
  /(^|-)mutations\.mjs$/.test(name),
);
const lists = await Promise.all(suites.map((name) => import(`./${name}`)));
const cases = lists.flatMap((list) => list.cases);
// Collected, not read from the source: most names come from it.each. No test runs, so more workers than vite.config.ts
// allows cannot upset one. --json comes last: a path after it is the file Vitest writes the list to, and here that
// would be a test file.
const workers = Math.max(4, Math.floor(availableParallelism() / 2));
const list = spawnSync(
  process.execPath,
  [
    vitest,
    'list',
    ...testFiles(cases),
    '--staticParse=false',
    `--maxWorkers=${workers}`,
    '--json',
  ],
  { encoding: 'utf8', maxBuffer: 64 * 1024 * 1024, windowsHide: true },
);
if (list.status !== 0) {
  console.error(`Vitest could not collect the tests.\n${list.stderr}`);
  process.exit(1);
}
// The list puts " > " between a test's describe blocks and its title, the reports a suite reads a space. A title can
// have a " > " of its own, so the names in the cases lose theirs too.
const plain = (name) => name.replaceAll(' > ', ' ');
const tests = JSON.parse(list.stdout).map((test) => ({
  file: fromWeb(test.file),
  name: plain(test.name),
}));
const stale = lists.flatMap((suite) => [
  ...staleCases(suite.cases),
  ...staleNames(
    suite.cases.map((c) => ({ ...c, expected: plain(c.expected) })),
    tests,
  ),
]);
if (stale.length) {
  console.error(
    `These no longer fit the code (${cases.length} mutants in ${suites.length} suites):\n  ${stale.join('\n  ')}`,
  );
  process.exit(1);
}
console.info(`${cases.length} mutants in ${suites.length} suites fit the code`);
