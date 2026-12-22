import { createHash } from 'node:crypto';
import { readFileSync, readdirSync } from 'node:fs';
import { resolve } from 'node:path';
import { expect, it } from 'vitest';
const frozen = {
  'expected/cs-5800-identity-only.json':
    '9e931b0a906a9ca46a2311944a73b7332c405d12c5e7d097d267cd07571831d0',
  'expected/cs-6140-everything.json':
    '19e3a37c5252baffb235608a2b6699885e7c26d4101d2e3cb25f183f5e789be3',
  'expected/derived-empty-strings.json':
    'c2bcff122fe1f9ec9ad65ca22964fb82e11f1e11e4bde238bf8399a534729241',
  'expected/derived-foreign-catalog-link.json':
    '63aceadf9d182e72ffef355ea78c218dd243ce220934421088cff66596c5a10c',
  'expected/derived-malformed-snapshot-id.json':
    '25cdbe54d3194abe105ee718246f281653de29ece8d2dee6dc7b266c91dd8e4e',
  'expected/derived-older-api-no-evidence.json':
    '47a067f155d4ca60ce4c902dd3059efaeb432138b43f7e44aa80d329b18bd538',
  'expected/derived-unknown-codes.json':
    '8c03539dd29feb4a72fde253a00d11f6b3b9840853d16e7e4aff2e75205b2a95',
  'expected/ds-5220-conflicts.json':
    '598d259cf4798f65fc28a168338d2c4c02b313b02f442c678c2a39425c0bd22d',
  'expected/synth-cs-9999-test-record.json':
    'e1d8f261e952d0d073ea27042151a8ae901b0295eb03c16c80988434d442fe26',
  'cs-5800-identity-only.json':
    '533120116667105fa78c63781e4d39a684a8138afd909177c459ac63ccbe1b4f',
  'cs-6140-everything.json':
    'ad568bed379ff115f3744a580b85d4f786c348514476be8447d5d56a2d618a1f',
  'derived-empty-strings.json':
    '7c727a0c00f11ef4e8d8c917f914329041309209005bfae1aa76b9ad0651137e',
  'derived-foreign-catalog-link.json':
    'd582d5087ca78d1cf768cf58925a675a4b258621adcc092f66bf2147e836218d',
  'derived-malformed-snapshot-id.json':
    '89982248452658a8cd7222c7346e423a3c26c7a000d1b0b6718c12bebf42abee',
  'derived-older-api-no-evidence.json':
    '7889f1f722048cf88e55916808d4adcba37057a6e1e40bd5a7863a09b9c0aac1',
  'derived-unknown-codes.json':
    '0cbe0b8af8228eaec57a0afa78cdb4d93733b87308eccdd0a4605814a3d36720',
  'ds-5220-conflicts.json':
    '06b33b299c94c0be60f424ab1305f4e52d8dae3f5250b365227864fa9b635532',
  'synth-cs-9999-test-record.json':
    '4d7f9a2bea15d7c8d433971c68b139c1782616070c35351adb948c8e59c54619',
} as const;
it('all 18 reviewer detail fixtures and goldens preserve original bytes and filenames', () => {
  const root = resolve('src/fixtures/course-detail');
  expect(
    readdirSync(root)
      .filter((p) => p.endsWith('.json'))
      .sort(),
  ).toEqual(
    Object.keys(frozen)
      .filter((p) => !p.includes('/'))
      .sort(),
  );
  expect(readdirSync(resolve(root, 'expected')).sort()).toEqual(
    Object.keys(frozen)
      .filter((p) => p.includes('/'))
      .map((p) => p.slice(9))
      .sort(),
  );
  for (const [path, hash] of Object.entries(frozen))
    expect(
      createHash('sha256')
        .update(readFileSync(resolve(root, path)))
        .digest('hex'),
      path,
    ).toBe(hash);
});
