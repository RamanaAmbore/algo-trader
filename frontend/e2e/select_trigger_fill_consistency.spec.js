/**
 * select_trigger_fill_consistency.spec.js
 *
 * Operator (2026-12-02): "the dropdown field background color is not
 * similar to automation dropdown background... keep similar elements
 * to similar colors, design using common css as much as possible."
 *
 * automation's `.aw-kind-select` trigger had a one-off lighter fill
 * (`rgba(255,255,255,0.10)`, 2026-10-17) so its Select.svelte dropdown
 * reads as a distinct "button" against its own CardHeader, whose own
 * tone is close to the trigger's base navy gradient. The derivatives
 * page's Legs/Paired/Exp Close picker (`.cand-view-select`) had no such
 * override and rendered the bare gradient, reading visibly different.
 *
 * Fix: promoted the literal to a shared token, `--select-trigger-fill-
 * dark` (app.css), and pointed BOTH dropdowns at it — so they can never
 * independently drift again, and any future dropdown needing the same
 * treatment reuses the same token instead of re-deriving its own value.
 *
 * Pure source checks — same technique the sibling scrollbar-consistency
 * specs in this file's neighborhood use.
 *
 * Run:
 *   cd frontend && npx playwright test select_trigger_fill_consistency
 */

import { test, expect } from '@playwright/test';
import { readFileSync } from 'fs';
import { fileURLToPath } from 'url';
import { dirname, join } from 'path';

const __filename = fileURLToPath(import.meta.url);
const __dirname = dirname(__filename);
const APP_CSS_PATH = join(__dirname, '..', 'src', 'app.css');
const AUTOMATION_PAGE_PATH = join(__dirname, '..', 'src', 'routes', '(algo)', 'automation', '+page.svelte');
const DERIVATIVES_PAGE_PATH = join(__dirname, '..', 'src', 'routes', '(algo)', 'admin', 'derivatives', '+page.svelte');

test.describe('Select trigger fill — shared token, no per-page drift', () => {
  test('--select-trigger-fill-dark token is defined once in app.css', () => {
    const css = readFileSync(APP_CSS_PATH, 'utf-8');
    const matches = css.match(/--select-trigger-fill-dark:\s*rgba\(255,\s*255,\s*255,\s*0\.10\);/g);
    expect(matches, 'token definition not found').toBeTruthy();
    expect(matches.length, 'token must be defined exactly once').toBe(1);
  });

  test('automation .aw-kind-select trigger references the shared token (not a literal)', () => {
    const src = readFileSync(AUTOMATION_PAGE_PATH, 'utf-8');
    const block = src.match(/\.aw-kind-select :global\(\.rbq-select-trigger\)\s*\{([^}]*)\}/);
    expect(block, '.aw-kind-select trigger rule not found').toBeTruthy();
    expect(block[1]).toMatch(/background:\s*var\(--select-trigger-fill-dark\)/);
    expect(block[1]).not.toMatch(/rgba\(255,\s*255,\s*255,\s*0\.10\)/);
  });

  test('derivatives .cand-view-select trigger references the SAME shared token', () => {
    const src = readFileSync(DERIVATIVES_PAGE_PATH, 'utf-8');
    const block = src.match(/\.cand-view-select :global\(\.rbq-select-trigger\)\s*\{([^}]*)\}/);
    expect(block, '.cand-view-select trigger override not found').toBeTruthy();
    expect(block[1]).toMatch(/background:\s*var\(--select-trigger-fill-dark\)/);
  });
});
