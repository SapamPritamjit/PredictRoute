const CATEGORY_LABELS = {
  shops: 'Shop',
  hospitals: 'Hospital',
  markets: 'Market',
  parking: 'Parking',
};

function safeImageUrl(value) {
  if (typeof value !== 'string') return null;
  try {
    const url = new URL(value);
    return url.protocol === 'https:' || url.protocol === 'http:' ? url.href : null;
  } catch {
    return null;
  }
}

export default function PlaceInfoCard({ place, onClose, onDirections }) {
  if (!place) return null;

  const imageUrl = safeImageUrl(place.photoUrl);
  const isPhoton = place.source === 'photon';
  const category = CATEGORY_LABELS[place.category]
    ?? place.category_label
    ?? place.place_type
    ?? 'Nearby place';
  const isSample = place.source === 'mock' || place.source === 'demo' || !place.source;
  const providerLabel = isPhoton
    ? 'Photon place search'
    : place.source === 'geoapify' ? 'Geoapify Places' : 'OpenStreetMap';
  const address = place.address || place.display_name;
  const coordinates = Number.isFinite(place.latitude) && Number.isFinite(place.longitude)
    ? `${place.latitude.toFixed(6)}, ${place.longitude.toFixed(6)}`
    : '';
  const detailFields = [
    ['Phone', place.phone],
    ['Website', place.website],
    ['Opening hours', place.opening_hours],
    ['OpenStreetMap object type', place.osm_type || place.osmType],
  ].filter(([, value]) => typeof value === 'string' && value.trim());

  return (
    <aside className="place-info-card floating-card" aria-labelledby="place-info-heading">
      <div className="place-info-header">
        <div>
          <span className="place-category">{category}</span>
          <h2 id="place-info-heading">{place.name}</h2>
        </div>
        <button className="place-close-button" type="button" onClick={onClose} aria-label="Close place details">
          <span aria-hidden="true">×</span>
        </button>
      </div>

      {imageUrl ? (
        <img className="place-photo" src={imageUrl} alt={place.name} loading="lazy" />
      ) : (
        <div className="place-photo-placeholder" role="img" aria-label="Place photos unavailable">
          {isPhoton ? 'Photos unavailable from Photon place search.' : 'Photos unavailable from this place provider.'}
        </div>
      )}

      {address && <p className="place-address">{address}</p>}
      {coordinates && <p className="place-coordinates">Coordinates: {coordinates}</p>}

      {detailFields.length > 0 && (
        <dl className="place-detail-fields">
          {detailFields.map(([label, value]) => {
            const safeUrl = label === 'Website' ? safeImageUrl(value) : null;
            return (
              <div key={label}>
                <dt>{label}</dt>
                <dd>
                  {safeUrl
                    ? <a href={safeUrl} target="_blank" rel="noreferrer">{value}</a>
                    : value}
                </dd>
              </div>
            );
          })}
        </dl>
      )}

      {Array.isArray(place.additionalInfo) && place.additionalInfo.length > 0 && (
        <ul className="place-additional-info">
          {place.additionalInfo.map((information) => <li key={information}>{information}</li>)}
        </ul>
      )}

      {isSample && (
        <p className="place-data-note">
          Sample place information. Address, photograph and live place details were not provided.
        </p>
      )}
      {place.discoveryStatus === 'cached' && (
        <p className="place-data-note">Cached {providerLabel} place result.</p>
      )}
      {place.discoveryStatus === 'live' && (
        <p className="place-data-note">Fresh result from {providerLabel}.</p>
      )}

      <button className="place-directions-button" type="button" onClick={() => onDirections(place)}>
        Directions
      </button>
    </aside>
  );
}
