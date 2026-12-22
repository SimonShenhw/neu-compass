import { readFileSync, readdirSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { expect, it } from 'vitest';
const frozen = {
  'chat-sample-1.json':
    '773011bd89db5ac71281fdf9e1e5ad942086bd9421c3fdecaa93305be881bb72',
  'chat-sample-2.json':
    '22760dd221cd5e711df7f7bc5470ced0c12c798f4577dd795a230e1bde23dc07',
  'chat-sample-3.json':
    'ad1c4fbb2f04ba98775f32772445a41df668e72485d59b1efc31cb05c99736b7',
  'chat-sample-4.json':
    '13dcdba80919a74c02b2e6e2df861e1d513ac892c852a6ca9664f36ab311ad77',
  'coop-401.json':
    'c69a6b3ae6b68837a0eb44b6e34ad0ec33b978ca1122c9aced17ed9ab928ca06',
  'coop-bad-level.json':
    'd40f8b6c54569705777f9c90a8a34a954183d45d0b8d3345a90c62bf304e8140',
  'coop-empty-interview.json':
    '8e3d0d2cb7e6bb4f0e9ab533ee8a4d1c7e9ac0f22713770e06c92fdf16aa0a8a',
  'coop-empty.json':
    '3a1436b135eca5264c055422c30ad014e7fa93a5592312161393b8a9ef1f1361',
  'coop-guest.json':
    '285a28563385590130c60897926e1a3039d8b675943bb7817803c2fb7f273cdd',
  'coop-malformed.json':
    'fd558c60bbe613351e04ccb05ade791c3b88b371599ab74115ef91f631c551c0',
  'coop-member-0.json':
    'ac6e83fce20ab56dca17f9aa72337e0308ddfd5093b4093cc47a2ab5fb186a43',
  'coop-member-1.json':
    '6671c1e7c13450e1b688c5c0e7aa6bf5e45d2bfa4a1947b8319261d69b645514',
  'coop-member-2.json':
    '4913a75f493efb305ea9206c763bf74eabad3d9877591f81937d50f2af289bfd',
  'coop-one-row.json':
    'e7d8bf4ad224e41255f2715ac307a8e43a20e361c11019b9d1b4ef05c7ef671b',
  'coop-text-edge.json':
    '7d73c7e99917195f31415a5624060353a8922a415c29e6788a82639410d877d3',
  'coop-third-row-malformed.json':
    'b98eb5964fdf987e3e8fcb1fe91af8f06337fa7e189ef25b4084266bc9826a1f',
  'curriculum-aai-ms.json':
    '977da0ff851d1f695f4db6898dfe2c0b46ab8d55037866de3b400fa3ca2d8ac0',
  'curriculum-ds-ms.json':
    '5450993c6853031e8ff3410180e6cdc4b9a250b5c3e9535c813f1138423d2444',
  'failure-429.json':
    '4734fd44a5b7e03ad5eb5fd1462f3f9eb2d57990f727fb0f0f5c82c32039344f',
  'failure-502-unreadable.json':
    '2129b5e8daa583e30602d1aa69595c1b42daa52eb0171170a66f95f7830f913b',
  'failure-503-transport.json':
    '381caecb5dd541c3b4ead3cc5167f8e394c31e217bd908a85ca156305fcd2d2c',
  'programs-empty.json':
    '84636fd0fee55eaa8170fd0c2a535f9b1255c08c3d9f3733cce8aeaf7076f4e5',
  'programs-malformed.json':
    '3df8bf105b32bfe1b07d1c765aa086e1f9ddc7c23f03629b50f6adfd8dfc06f8',
  'programs-reversed.json':
    '348f024f270ca1bdc57cd548ffcc08adaadf557f3367870e024da512b4f43cce',
  'programs-without-aai.json':
    '56017e1e3352612d808db558d4bb0f49d4e106e7f36f7b620d7f8a947469b4e8',
  'programs.json':
    '4f78e5123bdccc2ca62b42e6c2368eeb8279e88f45207d08a312dde836bdd897',
  'expected/aai-not-listed.json':
    'd62113640f989baf04bda51c44e54562d44aa76408552daf67fee65a22c9e579',
  'expected/coop-401.json':
    'c0fbf7f7effe9920bf8c2a622fb69d528419c41daf56d4baee4f568b4b86bf8d',
  'expected/coop-502-unreadable.json':
    'e5e1400ed1cb9ef74bb5cd323d8561bd9baf631d686e42e742c3ab61b42799c5',
  'expected/coop-503.json':
    '874c67cddcc4ddb9835753938e32bd744596411c38106da993e5c8a7c9fb150a',
  'expected/coop-bad-level.json':
    'cdea3cc4c94f66e5f669183603547e7a2fbb73f2030d8f3cf8ca3bb6db273490',
  'expected/coop-empty-interview.json':
    'd53c530be0ef5a1b6cb36951b1747694ca7c012a0f12e0df9949b90c48890900',
  'expected/coop-empty.json':
    '3764128d62886c61187f04d28a38f3dec8da2a3d233091920c85b8dbc0b426a5',
  'expected/coop-malformed.json':
    '704a3d70df55fa9f2521edddd4747ba0ec21a381a885de5ce562232766e5ad27',
  'expected/coop-one-row.json':
    '36b54dc9e351924a3b4dba26de3a9ca6c97d8a566b33093d934e19c0e18d5994',
  'expected/coop-text-edge.json':
    '412dff4a804ac9b55be84ce188b4b394070e70bdbe23ce2794c8dbb6afba4597',
  'expected/coop-third-row-malformed.json':
    'dd665b08cb6b45edbe530239b1672722317feac84286c5c1e3821cb3effcbe78',
  'expected/featured-order.json':
    '12c3f31da1fd324cdf5320003acd8efe7179def80d821ccf59f8243c0d4e3a4f',
  'expected/guest.json':
    '73f525e3ec470fa9b0ea444ea9c98f6f61c2a6dea184002bcb5d6c6d6d8ce7c5',
  'expected/lock-vectors.json':
    '81038b0bad0a5188de6d1349b59fa2b28d0fd9435d7c8f6ea24a1f032c5d8710',
  'expected/member-0.json':
    '5f08f37b106b544915bca242b022ee0c9cf76c871de6fc2ccfc14670063c2aa1',
  'expected/member-1.json':
    'dec2dfaf6204cd8f53d84917b42e7ae396284fe07190a288139128ee794dcdc3',
  'expected/member-2.json':
    'd9845f4bf305235b424433b5ef878360e388b900d2049b4c47de000ae1d96991',
  'expected/no-programs.json':
    '5c73fe57299e689a0388e66b323ed97c58a07173db1ae8e3167bfcc5c05c4878',
  'expected/nothing-at-all.json':
    '84795138de89d9ed947584516ae05a3dc38dae8eb257cac7768d149de1b1f381',
  'expected/programs-429.json':
    '677a8ed718e0148e12c772d1e1d2ff8f4898296acc9d6607796b84486899e7c2',
  'expected/programs-503.json':
    '1eace4e1942381a92487ac2570e68ad9d69afe83aa8eb4a0f3b0bbaa510919c7',
  'expected/programs-malformed.json':
    '5515fd65b48dd5c7896a624f4721a0e8c00614c44eb00618d93a497a88123217',
  'expected/transient-vectors.json':
    '26e80df4c83159fdceadcd5d36b534bb679a7e2563fc4f84454e6cfb8fbb6cc9',
  'expected/two-failures-one-notice.json':
    'b3190b7df3acd17e2ebe72792eac3b35fd28eb10129e032e287dcadba50940d6',
};
it('freezes all 50 landing fixture names and original bytes', () => {
  const base = 'src/fixtures/landing/';
  const names = ['', 'expected/'].flatMap((dir) =>
    readdirSync(base + dir)
      .filter((f) => f.endsWith('.json'))
      .map((f) => dir + f),
  );
  expect(names.sort()).toEqual(Object.keys(frozen).sort());
  expect(names).toHaveLength(50);
  for (const [name, hash] of Object.entries(frozen))
    expect(
      createHash('sha256')
        .update(readFileSync(base + name))
        .digest('hex'),
      name,
    ).toBe(hash);
});
