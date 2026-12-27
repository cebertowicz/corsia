/**
 * Keeps one read open at a time. A browser holds few connections to one server, so a read asked for while one is running
 * waits, and however many are asked for become one more after it. `cancel` aborts the open read and forgets the one
 * waiting. `read` settles its own failures, and adopts nothing once its signal has aborted.
 */
export function oneAtATime(read: (signal: AbortSignal) => Promise<void>): { run: () => Promise<void>; cancel: () => void } {
	let running: Promise<void> | null = null;
	let again = false;
	let open = new AbortController();

	function run(): Promise<void> {
		if (running) {
			again = true;
			return running;
		}
		const { signal } = open;
		const mine: Promise<void> = (async () => {
			// A cancelled run stops here: the run that replaced it owns `again` from then on.
			do {
				again = false;
				await read(signal);
			} while (again && !signal.aborted);
		})().finally(() => {
			if (running === mine) running = null;
		});
		running = mine;
		return mine;
	}

	function cancel(): void {
		open.abort();
		open = new AbortController();
		running = null;
		again = false;
	}

	return { run, cancel };
}
