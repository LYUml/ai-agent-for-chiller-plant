import {readInflux} from '../src/influx.js';
try {
  const input=process.argv[2];
  console.log(await readInflux(input===undefined?undefined:Number(input)));
} catch(error) {
  console.error(error.message);
  process.exitCode=1;
}
