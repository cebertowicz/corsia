/** A file for the attachment viewer. The caller names its kind from the attachment's own record. */
export type LightboxFile = { url: string; kind: 'image' | 'pdf' };

export type OpenLightbox = (file: LightboxFile) => void;
