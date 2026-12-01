import {readFileSync} from 'node:fs';
import {parseEnv} from 'node:util';
import {InfluxDB, flux} from '@influxdata/influxdb-client';

export async function readInflux(unit, env) {
  if (!env) {
    try {env=parseEnv(readFileSync(new URL('../.influx.env',import.meta.url),'utf8'));}
    catch {throw Error('请先配置本地 .influx.env。');}
  }
  const required=['INFLUX_URL','INFLUX_TOKEN','INFLUX_ORG','INFLUX_BUCKET'];
  if(unit!==undefined){
    if(![2,3].includes(unit)) throw Error('仅支持 2、3 号机。');
    required.push('INFLUX_MEASUREMENT');
    if(!env['INFLUX_FIELD_'+unit]) required.push('INFLUX_FIELD','INFLUX_UNIT_TAG','INFLUX_UNIT_'+unit);
  }
  const missing=required.filter(k=>!env[k]?.trim());
  if(missing.length) throw Error('缺少配置 '+missing.join('、'));
  const unitField=env['INFLUX_FIELD_'+unit];
  const field=unitField || env.INFLUX_FIELD;
  let rows;
  try {
    const client=new InfluxDB({url:env.INFLUX_URL,token:env.INFLUX_TOKEN,timeout:10000});
    const query=unit===undefined
      ? flux`import "influxdata/influxdb/schema"
          schema.measurements(bucket: ${env.INFLUX_BUCKET}, start: -30d) |> limit(n: 20)`
      : flux`from(bucket: ${env.INFLUX_BUCKET}) |> range(start: -24h)
          |> filter(fn: (r) => r._measurement == ${env.INFLUX_MEASUREMENT} and r._field == ${field})
          ${unitField ? flux`` : flux`|> filter(fn: (r) => r[${env.INFLUX_UNIT_TAG}] == ${env['INFLUX_UNIT_'+unit]})`}
          |> last() |> group() |> limit(n: 2)`;
    rows=await client.getQueryApi(env.INFLUX_ORG).collectRows(query);
  } catch(error) {
    throw Error('InfluxDB 查询失败'+(Number.isInteger(error.statusCode)?'（HTTP '+error.statusCode+'）':'')+'，请检查地址、网络和读取权限。');
  }
  if(unit===undefined) return 'InfluxDB 查询成功。近 30 天的 measurement（最多 20 项）：'+(rows.map(r=>r._value).join('、')||'无');
  if(!rows.length) return 'InfluxDB：'+unit+' 号机近 24 小时没有匹配的数据。';
  if(rows.length>1) return 'InfluxDB：匹配多个数据序列，请核对点位映射。';
  return 'InfluxDB：'+unit+' 号机 '+field+' = '+rows[0]._value+'，采样时间 '+rows[0]._time+'。';
}

// Resolve read requests after the SQLite transaction, including replayed clarifications.
export async function resolvePlantReply(reply, read=readInflux) {
  const request=/^influx-read:(2|3|report)$/.exec(reply);
  if(!request) return reply;
  const units=request[1]==='report'?[2,3]:[Number(request[1])];
  const readings=await Promise.all(units.map(async unit=>{
    try {return await read(unit);}
    catch(error){return unit+' 号机：'+error.message;}
  }));
  return [...readings,'开停状态待核对反馈点。'].join('\n');
}
