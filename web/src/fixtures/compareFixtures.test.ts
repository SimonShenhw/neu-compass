import { createHash } from 'node:crypto';
import { readFileSync, readdirSync } from 'node:fs';
import { resolve } from 'node:path';
import { expect, it } from 'vitest';
const expected = {
  'course-404.json':
    'fdb9a0c698edcbbba0eee65b67b7e1a222d26f4d53a7dd56837220ec8d94ca4e',
  'course-cs-5100.json':
    'c8b5cf245eb6186642128536c2edda6cfe0e536f39e1a38bf44f0e2f06027e99',
  'course-cs-5800-requisites-unavailable.json':
    '97e0a5e9df9c83e58f4f37f19769c9e2e8acbd45562914822694cfb2fa5104f7',
  'course-cs-5800.json':
    'f47777b9bd82f4db46d2b3621f12abc91fbfcc1502cd7bf197ba5e404802f0ba',
  'course-cs-6140.json':
    'a05c730f7a3535be5809979f4242ecb978e51fd4f14a7ddafe9bcbe76a2f0bd3',
  'course-cs-7800.json':
    'fd3025988f7fdb23e6e0fd3b380aad7469395ec7b00739d5c819f85da00472eb',
  'course-ds-5220.json':
    '4e2c618875219086d11cf835a23c006b9f1e191be1c482825d27850e40f752bd',
  'expected/course-cs-5100.json':
    'eb0a4dfa3b3d983ab0964c8d31fc2885bce0a471770201413ccd1ed61b1990d8',
  'expected/course-cs-5800-requisites-unavailable.json':
    '3a53de2a1dff62bd13866e04ee750f41fb8c91b87c8fe99abb5874696a5e5a73',
  'expected/course-cs-5800.json':
    'a087c0a2213302a5fb302fcab6addabef149110ae7b035e45344470e25ea7e64',
  'expected/course-cs-6140.json':
    '496c32073e45d9ec75acc2d7b7aa9ae11d222947c5be15264498153be018d8b4',
  'expected/course-cs-7800.json':
    'b99663fb6a55ae915b9ac3c5b44d5a693064e9cd2f7a9cf3812d25e7792d8247',
  'expected/course-ds-5220.json':
    'bc2ba126eda5e3fb59952a05a5b2116eeddf5bb6daea0ec638c6334ceccdad35',
};
it('all 13 comparison API exports and golden files preserve source bytes', () => {
  const root = resolve(process.cwd(), 'src/fixtures/compare');
  const actual = readdirSync(root, { recursive: true, withFileTypes: true })
    .filter((entry) => entry.isFile())
    .map((entry) => resolve(entry.parentPath, entry.name));
  expect(actual.sort()).toEqual(
    Object.keys(expected)
      .map((name) => resolve(root, name))
      .sort(),
  );
  for (const [name, hash] of Object.entries(expected))
    expect(
      createHash('sha256')
        .update(readFileSync(resolve(root, name)))
        .digest('hex'),
      name,
    ).toBe(hash);
});
