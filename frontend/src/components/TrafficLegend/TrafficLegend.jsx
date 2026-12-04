import Icon from '../Icon.jsx';

const TRAFFIC_LEVELS = [
  { id: 'smooth', label: 'Smooth' },
  { id: 'moderate', label: 'Moderate' },
  { id: 'heavy', label: 'Heavy' },
];

export default function TrafficLegend({ variant = 'floating' }) {
  return (
    <aside className={`traffic-legend traffic-legend--${variant}`} aria-label="Illustrative traffic conditions">
      <div className="traffic-legend-title"><Icon name="info" size={14} /> Traffic conditions</div>
      <div className="traffic-legend-items">
        {TRAFFIC_LEVELS.map((level) => (
          <span className="traffic-legend-item" key={level.id}>
            <span className={`traffic-line traffic-line--${level.id}`} /> {level.label}
          </span>
        ))}
      </div>
      <p>Illustrative traffic · not live</p>
    </aside>
  );
}
