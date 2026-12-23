import { useEffect, useState } from "react";

/** Header above and floating composer below cover the thread, so they do not count as visible area. */
const THREAD_MARGIN = "-60px 0px -120px 0px";

/** Whether the element matching `selector` is on screen. Starts as true so stand-ins do not flash before the first measurement. */
export function useInView(selector: string | null): boolean {
  const [inView, setInView] = useState(true);
  useEffect(() => {
    const element = selector ? document.querySelector(selector) : null;
    if (!element) {
      setInView(false);
      return;
    }
    const observer = new IntersectionObserver(
      (entries) => setInView(entries[entries.length - 1].isIntersecting),
      { rootMargin: THREAD_MARGIN }
    );
    observer.observe(element);
    return () => observer.disconnect();
  }, [selector]);
  return inView;
}
