export const DEFAULT_API_TARGET = 'http://127.0.0.1:8000';

export function resolveApiTarget(environment = process.env) {
  const configuredTarget = environment.PREDICTROUTE_API_TARGET?.trim();
  if (!configuredTarget) return DEFAULT_API_TARGET;

  let parsedTarget;
  try {
    parsedTarget = new URL(configuredTarget);
  } catch {
    throw new TypeError('PREDICTROUTE_API_TARGET must be an absolute HTTP or HTTPS URL.');
  }

  if (!['http:', 'https:'].includes(parsedTarget.protocol) || !parsedTarget.host) {
    throw new TypeError('PREDICTROUTE_API_TARGET must be an absolute HTTP or HTTPS URL.');
  }

  return configuredTarget.replace(/\/+$/, '');
}
