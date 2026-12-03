export function placeLine({ all, onlyCorsia = false, names, unknown = 0, empty = 'Choose where it works', plus = false }: {
	all: boolean; onlyCorsia?: boolean; names: string[]; unknown?: number; empty?: string; plus?: boolean;
}): string {
	if (all) return 'All projects';
	if (onlyCorsia) return 'Only CORSIA';
	const extra = Math.max(0, names.length - 2) + unknown;
	const shown = names.slice(0, 2).join(', ');
	if (extra) return `${shown ? `${shown}, ` : ''}${plus ? '+' : ''}${extra} more`;
	return shown || empty;
}
