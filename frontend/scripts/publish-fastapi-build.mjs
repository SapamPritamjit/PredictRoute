import { cp, mkdir, readFile, writeFile } from 'node:fs/promises';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const frontendDir = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const buildDir = resolve(frontendDir, 'build');
const publishedAssetsDir = resolve(frontendDir, 'assets');

await mkdir(publishedAssetsDir, { recursive: true });
await cp(resolve(buildDir, 'assets'), publishedAssetsDir, {
  recursive: true,
  force: true,
});
const builtHtml = await readFile(resolve(buildDir, 'index.html'), 'utf8');
await writeFile(resolve(frontendDir, 'react-index.html'), builtHtml.replace(/\r\n?/g, '\n'));

console.log('Published React FastAPI entry point and hashed assets without clearing frontend files.');
