// Export the directory's own vector mark to install and favicon sizes.
import {readFileSync,writeFileSync,mkdirSync} from 'node:fs';
import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
process.chdir(fileURLToPath(new URL('../assets',import.meta.url)));
const mark=readFileSync('favicon.svg','utf8');
const opaque=mark.replace(' rx="13"','');
const maskable=opaque.replace('  <path','  <g transform="translate(5.28 5.28) scale(.78)">\n  <path').replace('</svg>','  </g>\n</svg>');
mkdirSync('icons',{recursive:true});
writeFileSync('icons/maskable.svg',maskable);
function png(svg,size){
  return execFileSync('rsvg-convert',['-w',String(size),'-h',String(size)],{input:svg});
}
for(const size of [192,512]) writeFileSync('icons/app-'+size+'.png',png(mark,size));
writeFileSync('icons/maskable-512.png',png(maskable,512));
writeFileSync('icons/apple-touch-icon.png',png(opaque,180));
const sizes=[16,32,48];
const entries=Buffer.alloc(6+sizes.length*16);
entries.writeUInt16LE(1,2);
entries.writeUInt16LE(sizes.length,4);
const parts=[entries];
let at=entries.length;
for(const [i,size] of sizes.entries()){
  const blob=png(mark,size), row=6+16*i;
  entries[row]=size;
  entries[row+1]=size;
  entries.writeUInt16LE(1,row+4);
  entries.writeUInt16LE(32,row+6);
  entries.writeUInt32LE(blob.length,row+8);
  entries.writeUInt32LE(at,row+12);
  parts.push(blob);
  at+=blob.length;
  if (size===32) writeFileSync('icons/favicon-32.png',blob);
}
writeFileSync('favicon.ico',Buffer.concat(parts));
