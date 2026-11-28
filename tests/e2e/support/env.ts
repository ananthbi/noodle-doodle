/** Endpoints of the running compose stack (see playwright.config.ts). */
export const API_URL = (process.env.API_URL ?? "http://localhost:8000").replace(/\/+$/, "");
export const MOCK_VENDOR_URL = (process.env.MOCK_VENDOR_URL ?? "http://localhost:8900").replace(/\/+$/, "");
