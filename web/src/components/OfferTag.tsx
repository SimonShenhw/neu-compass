import styles from './OfferTag.module.css';

// Whether a course has classes this term, after its name; the words say it, never the look alone.
export function OfferTag({ children }: { children: string }) {
  return <small className={styles.tag}>{children}</small>;
}
