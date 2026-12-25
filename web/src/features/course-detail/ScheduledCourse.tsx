import type { ScheduledCourse as Course } from '../../api/resolve';
import { CourseCode } from '../../components/CourseCode';
import { DetailText } from './DetailPrimitives';
import { DetailSchedule } from './DetailSchedule';
import styles from './CourseDetail.module.css';

// The course page of a course this site's catalog lacks and the class schedule has: a new one, or special topics.
export function ScheduledCourse({ course }: { course: Course }) {
  return (
    <section aria-label="课程详情" className={styles.detail} data-course-detail>
      <header data-kind="header" className={styles.header}>
        <span data-code className={styles.code}>
          <CourseCode size="lg">{course.code}</CourseCode>
        </span>
        <h2 data-name>{course.name ?? '专题课，各班题目不同'}</h2>
      </header>
      <DetailText kind="note">
        本站还没有这门课的介绍和先修要求，下面只有学校课表上的信息。
      </DetailText>
      <DetailSchedule value={course.class_schedule} code={course.code} />
    </section>
  );
}
