import Icon from '../Icon.jsx';

export default function Navbar({ hasApiRoute = false }) {
  return (
    <header className="topbar" aria-label="PredictRoute">
      <div className="brand-lockup">
        <span className="brand-mark"><Icon name="route" size={20} strokeWidth={2} /></span>
        <span className="brand-name">Predict<span>Route</span></span>
        <span className="brand-divider" />
        <span className="brand-context">Delhi route planner</span>
      </div>
      <div className="topbar-meta">
        <span className="region-pill"><Icon name="pin" size={15} /> Delhi / NCR</span>
        <span className="demo-pill"><span className="demo-dot" /> {hasApiRoute ? 'API route' : 'Illustrative demo'}</span>
      </div>
    </header>
  );
}
