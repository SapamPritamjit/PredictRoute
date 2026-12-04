import { ENERGY_TYPE_DETAILS } from '../../services/energyEstimate.js';
import {
  getEnergyEstimateNotice,
  getVehicleCategoryForTravelMode,
} from '../../services/travelMode.js';

export default function VehicleEnergyProfile({
  energyProfile = { energyType: 'petrol' },
  travelMode = 'car',
  onEnergyProfileChange,
}) {
  const estimateUnavailableMessage = getEnergyEstimateNotice(travelMode);
  const hasVehicleProfile = Boolean(getVehicleCategoryForTravelMode(travelMode));

  return (
    <section
      className="energy-profile-section energy-profile-section--planner"
      aria-labelledby="energy-profile-heading-planner"
    >
      <div className="energy-profile-heading">
        <h3 id="energy-profile-heading-planner">Energy type</h3>
        <span>Approximate estimate</span>
      </div>

      <div className="energy-profile-grid energy-profile-grid--planner">
        <label className="energy-profile-field">
          <span>Energy type</span>
          <select
            aria-label="Energy type"
            value={energyProfile.energyType}
            onChange={(event) => onEnergyProfileChange?.('energyType', event.target.value)}
          >
            {Object.entries(ENERGY_TYPE_DETAILS).map(([value, details]) => (
              <option key={value} value={value}>{details.label}</option>
            ))}
          </select>
        </label>
      </div>

      {hasVehicleProfile ? (
        <p className="energy-profile-note" role="note">
          Efficiency and energy prices come from backend reference defaults for the selected travel mode and energy type.
          Motorcycle selection affects estimates only; routing remains car-based.
        </p>
      ) : (
        <p className="energy-profile-status" role="status">{estimateUnavailableMessage}</p>
      )}
    </section>
  );
}
