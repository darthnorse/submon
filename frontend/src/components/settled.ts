import { useEffect, useState } from "react";

/** The value once it has stayed the same for so many milliseconds. The first one counts at once. */
export function useSettled<Value extends string | number>(value: Value, wait: number): Value {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    if (value === settled) return;
    const timer = setTimeout(() => setSettled(value), wait);
    return () => clearTimeout(timer);
  }, [value, settled, wait]);
  return settled;
}
