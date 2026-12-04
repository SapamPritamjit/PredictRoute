import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

const plannerSource = readFileSync(new URL('./RoutePlanner.jsx', import.meta.url), 'utf8');
const autocompleteHookSource = readFileSync(new URL('../../hooks/usePlaceAutocomplete.js', import.meta.url), 'utf8');
const reducerSource = readFileSync(new URL('../../store/routeReducer.js', import.meta.url), 'utf8');
const appSource = readFileSync(new URL('../../App.jsx', import.meta.url), 'utf8');
const stylesSource = readFileSync(new URL('../../styles/global.css', import.meta.url), 'utf8');

function fieldFocusHandler(source) {
  return source.match(/onFocus=\{\(\) => \{([\s\S]*?)\}\}/)?.[1] ?? '';
}

test('From and To open local Popular places on empty focus without starting a search', () => {
  assert.match(plannerSource, /<LocationField\s+kind="origin"/);
  assert.match(plannerSource, /<LocationField\s+kind="destination"/);
  assert.match(plannerSource, /const showSuggestions = focused/);
  assert.match(plannerSource, /\{isQueryEmpty \? \([\s\S]*?Popular places/);
  assert.match(plannerSource, /import \{ POPULAR_DELHI_PLACES \} from '[^']+popularPlaces\.js'/);
  assert.doesNotMatch(fieldFocusHandler(plannerSource), /search|fetch|request/i);
  assert.match(autocompleteHookSource, /return searchRef\.current\.search\(query, setState\)/);
});

test('focusing a location field does not invalidate existing route results', () => {
  assert.doesNotMatch(fieldFocusHandler(plannerSource), /onChange|onSelect|clearRoutes|cancelPendingRoute/);
});

test('typing replaces popular places with live results, loading, empty, and failure states', () => {
  assert.match(plannerSource, /usePlaceAutocomplete\(value\)/);
  assert.match(plannerSource, /const suggestions = isQueryEmpty\s*\? POPULAR_DELHI_PLACES\s*: hasCurrentSearch \? search\.suggestions : \[\]/);
  assert.match(plannerSource, /Searching places…/);
  assert.match(plannerSource, /search\.error/);
  assert.match(plannerSource, /No matching place was found inside the Delhi\/NCR search bounds/);
  assert.match(autocompleteHookSource, /searchRef\.current\.cancel\(\)/);
});

test('mouse and keyboard selection use the highlighted place and its stored coordinates', () => {
  assert.match(plannerSource, /onClick=\{\(\) => selectPlace\(place\)\}/);
  assert.match(plannerSource, /event\.key === 'Enter' && activeIndex >= 0 && suggestions\[activeIndex\]/);
  assert.match(plannerSource, /event\.key === 'ArrowDown' \|\| event\.key === 'ArrowUp'/);
  assert.match(plannerSource, /event\.key === 'Escape'/);
  assert.match(plannerSource, /onSelect\(place\)/);
  assert.match(plannerSource, /aria-activedescendant=/);
  assert.match(appSource, /actions\.selectLocation\(field, place\)/);
  assert.match(reducerSource, /\[action\.field\]: name/);
  assert.match(reducerSource, /\$\{action\.field\}Place`\]: place/);
});

test('each field closes on outside pointer input and dropdowns layer above planner content', () => {
  assert.match(plannerSource, /fieldRef\.current\?\.contains\(event\.target\)/);
  assert.match(plannerSource, /document\.addEventListener\('pointerdown', closeWhenOutside\)/);
  assert.match(plannerSource, /document\.removeEventListener\('pointerdown', closeWhenOutside\)/);
  assert.match(stylesSource, /\.autocomplete-listbox\s*\{[\s\S]*?position: absolute;[\s\S]*?z-index: 20;/);
  assert.match(stylesSource, /\.location-autocomplete:focus-within\s*\{\s*z-index: 12;/);
  assert.match(stylesSource, /\.autocomplete-option\[aria-selected='true'\]/);
});

test('route request generations guard against late responses after edits', () => {
  assert.match(appSource, /routeRequestIdRef\.current !== requestId/);
  assert.match(appSource, /routeRequestIdRef\.current === requestId/);
  assert.match(appSource, /controller\.signal\.aborted/);
  assert.match(reducerSource, /state\.activeRouteRequestId !== action\.requestId/);
});

test('editing or clearing an input removes its selected place before route submission', () => {
  assert.match(plannerSource, /onChange\(''\)/);
  assert.match(appSource, /actions\.setLocation\(field, value\)/);
  assert.match(reducerSource, /\$\{action\.field\}Place`\]: null/);
  assert.match(plannerSource, /disabled=\{isLoading \|\| !canSubmitRoute\(originPlace, destinationPlace\)\}/);
});
