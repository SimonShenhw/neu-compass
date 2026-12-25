import {
  campusLabel,
  dayLabel,
  parseCourseSchedule,
  placesLabel,
  searchNeuUrl,
  sectionLine,
  sectionsByPlace,
  termLabel,
  type ClassSection,
} from '../../models/classSchedule';
import { DetailDisclosure, DetailText } from './DetailPrimitives';
import styles from './CourseDetail.module.css';

const MAX_LINES = 8;
const MAX_PAST = 6;

function Lines({ lines }: { lines: string[] }) {
  return (
    <ul>
      {lines.map((line, index) => (
        <li key={index}>{line}</li>
      ))}
    </ul>
  );
}
function Campus({
  name,
  sections,
}: {
  name: string;
  sections: ClassSection[];
}) {
  if (sections.length === 0) return null;
  const lines = sections.map(sectionLine);
  return (
    <div>
      <h4>{name}</h4>
      <Lines lines={lines.slice(0, MAX_LINES)} />
      {lines.length > MAX_LINES && (
        <DetailDisclosure label={`还有 ${lines.length - MAX_LINES} 行`}>
          <Lines lines={lines.slice(MAX_LINES)} />
        </DetailDisclosure>
      )}
    </div>
  );
}

export function DetailSchedule({
  value,
  code,
}: {
  value: unknown;
  code: string;
}) {
  const schedule = parseCourseSchedule(value);
  if (!schedule) return null;
  const { sections, arranged, past, past_since } = schedule;
  const term = termLabel(schedule.term);
  const heading = `${term}开课${schedule.ended ? '（这学期已经结束）' : ''}`;
  const { boston, online, elsewhere } = sectionsByPlace(schedule);
  const none = sections.length === 0 && arranged === 0;
  const earlier = past
    .slice(0, MAX_PAST)
    .map((p) => `${termLabel(p)}（${placesLabel(p.places)}）`)
    .join('、');
  const more = past.length - MAX_PAST;
  return (
    <section aria-label={heading} className={styles.schedule}>
      <DetailText kind="heading">{heading}</DetailText>
      <Campus name="波士顿" sections={boston} />
      <Campus name="线上" sections={online} />
      {elsewhere.length > 0 && (
        <DetailText>{`别的校区：${elsewhere.map(([campus, count]) => `${campusLabel(campus)} ${count} 个班`).join('、')}`}</DetailText>
      )}
      {sections.length === 0 && arranged > 0 && (
        <DetailText>
          单独安排，没有固定时间（论文、项目、独立研究这类），要自己联系老师或项目。
        </DetailText>
      )}
      {none && <DetailText>{`${term}的课表上没有这门课。`}</DetailText>}
      {past.length > 0 && (
        <DetailText>{`以前开过：${earlier}${more > 0 ? `…更早还有 ${more} 个学期` : ''}`}</DetailText>
      )}
      {none && past.length === 0 && past_since && (
        <DetailText>{`从 ${termLabel(past_since)}起的课表上都没有。`}</DetailText>
      )}
      <DetailText kind="note">
        {`课表是 ${dayLabel(schedule.checked_on)}查的`}
        {/* SearchNEU has a page of classes only for a course that has some this term. */}
        {sections.length > 0 ? (
          <>
            。空位、任课老师和班号看{' '}
            <a
              href={searchNeuUrl(schedule, code)}
              target="_blank"
              rel="noopener noreferrer"
            >
              SearchNEU
            </a>
            （学生做的网站）或{' '}
          </>
        ) : (
          '，之后有没有变看 '
        )}
        <a href={schedule.source_url} target="_blank" rel="noopener noreferrer">
          官方课表
        </a>
        。
      </DetailText>
    </section>
  );
}
