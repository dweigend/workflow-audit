/** Single-select toggle groups emit '' when the active item is clicked again. Keep a value. */
export const keep = <T extends string>(next: string, current: T): T =>
	next ? (next as T) : current;
