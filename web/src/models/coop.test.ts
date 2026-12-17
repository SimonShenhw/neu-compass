import { readFileSync } from 'node:fs';
import { expect, it } from 'vitest';
import { COOP_LIMITS } from './coop';

interface Field {
  maxLength?: number;
  maxItems?: number;
  type?: string;
  anyOf?: Field[];
  items?: Field;
}
const upload = (
  JSON.parse(readFileSync('openapi.json', 'utf8')) as {
    components: {
      schemas: { CoopUploadRequest: { properties: Record<string, Field> } };
    };
  }
).components.schemas.CoopUploadRequest.properties;
// A nullable field's cap is on its string branch.
const text = (name: string) => {
  const field = upload[name]!;
  return (field.anyOf?.find((branch) => branch.type === 'string') ?? field)
    .maxLength;
};
it('the form checks the caps POST /coop has (openapi.json), so a change on either side fails here', () => {
  expect({
    company: text('company'),
    role: text('role'),
    coop_term: text('coop_term'),
    interview_summary: text('interview_summary'),
    technical_questions: text('technical_questions'),
    salary_range_usd: text('salary_range_usd'),
    relatedCourses: upload.related_courses!.maxItems,
    relatedCourse: upload.related_courses!.items!.maxLength,
  }).toEqual(COOP_LIMITS);
});
