// Whether the mutation suites still fit the code, in seconds: each mutant's anchor is once in the file it changes, and
// the test it names is one Vitest collects. Nothing is changed, and neither a test nor a mutant runs.
import { spawnSync } from 'node:child_process';
import { readdirSync } from 'node:fs';
import { availableParallelism } from 'node:os';
import {
  fromWeb,
  staleAnchors,
  staleNames,
  testFiles,
  vitest,
} from './mutation-runner.mjs';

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
const tests = JSON.parse(list.stdout).map((test) => ({
  file: fromWeb(test.file),
  name: test.name.replaceAll(' > ', ' '),
}));
const stale = [...staleAnchors(cases), ...staleNames(cases, tests)];
if (stale.length) {
  console.error(
    `${stale.length} of ${cases.length} mutants no longer fit the code:\n  ${stale.join('\n  ')}`,
  );
  process.exit(1);
}
console.info(`${cases.length} mutants in ${suites.length} suites fit the code`);
