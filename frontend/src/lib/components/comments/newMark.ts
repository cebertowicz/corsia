/** A comment card's newest New mark: on the reply itself while its thread shows its replies, in the card's first row while it is a preview. */
export const newestMark = (card: Element): HTMLElement | null => [...card.querySelectorAll<HTMLElement>('.ct-new')].at(-1) ?? null;

/** The newest reply a card marks New, once the card shows its replies. */
export const newestNewReply = (card: Element): HTMLElement | null => newestMark(card)?.closest<HTMLElement>('[data-reply-id]') ?? null;
