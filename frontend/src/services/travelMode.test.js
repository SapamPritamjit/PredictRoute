import assert from 'node:assert/strict';
import test from 'node:test';
import {
  getEnergyEstimateNotice,
  getTravelModeNotice,
  getVehicleCategoryForTravelMode,
  SUPPORTED_ROUTING_MODES,
  TRAVEL_MODES,
} from './travelMode.js';

test('all five vehicle preferences are available while the routing engine supports car only', () => {
  assert.deepEqual(TRAVEL_MODES.map(({ id }) => id), [
    'car',
    'motorcycle',
    'bus',
    'bicycle',
    'walking',
  ]);
  assert.deepEqual(SUPPORTED_ROUTING_MODES, ['car']);
});

test('travel mode maps directly to only the supported vehicle estimate categories', () => {
  assert.equal(getVehicleCategoryForTravelMode('car'), 'car');
  assert.equal(getVehicleCategoryForTravelMode('motorcycle'), 'motorcycle');
  assert.equal(getVehicleCategoryForTravelMode('bus'), null);
  assert.equal(getVehicleCategoryForTravelMode('bicycle'), null);
  assert.equal(getVehicleCategoryForTravelMode('walking'), null);
  assert.equal(getVehicleCategoryForTravelMode('scooter'), null);
});

test('unsupported estimate modes are clearly identified', () => {
  assert.equal(getEnergyEstimateNotice('car'), '');
  assert.equal(getEnergyEstimateNotice('motorcycle'), '');
  for (const mode of ['bus', 'bicycle', 'walking']) {
    assert.match(getEnergyEstimateNotice(mode), /Energy estimates are unavailable/);
  }
});

test('non-car preferences explain that they do not change calculated routes', () => {
  assert.equal(getTravelModeNotice('car'), '');

  for (const mode of ['motorcycle', 'bus', 'bicycle', 'walking']) {
    const notice = getTravelModeNotice(mode);
    assert.match(notice, /saved preference only/);
    assert.match(notice, /car routes only/);
    assert.match(notice, /will not change the route/);
  }
});
