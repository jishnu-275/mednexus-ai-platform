import "@testing-library/jest-dom/vitest";
import { configure } from "@testing-library/react";

// Lazy-loaded pages can take over a second to compile on the first render when test files run in
// parallel; the default 1 s wait made findBy* queries flaky.
configure({ asyncUtilTimeout: 5000 });
