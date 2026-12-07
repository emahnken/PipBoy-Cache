/* WGS84 Krueger transverse Mercator and standard-zone MGRS. */
(function (root) {
  'use strict';
  const rad = Math.PI / 180, a = 6378137, f = 1 / 298.257223563;
  const n = f / (2 - f), e = Math.sqrt(f * (2 - f));
  const A = a / (1 + n) * (1 + n*n/4 + n**4/64 + n**6/256), k = 0.9996;
  const alpha = [0, n/2-2*n*n/3+5*n**3/16+41*n**4/180-127*n**5/288+7891*n**6/37800,
    13*n*n/48-3*n**3/5+557*n**4/1440+281*n**5/630-1983433*n**6/1935360,
    61*n**3/240-103*n**4/140+15061*n**5/26880+167603*n**6/181440,
    49561*n**4/161280-179*n**5/168+6601661*n**6/7257600,
    34729*n**5/80640-3418889*n**6/1995840, 212378941*n**6/319334400];
  const bands = 'CDEFGHJKLMNPQRSTUVWX', rows = 'ABCDEFGHJKLMNPQRSTUV';
  const columns = ['STUVWXYZ','ABCDEFGH','JKLMNPQR'];
  function latLonToUtm(lat, lon, zone) {
    zone = zone === undefined ? Math.min(60, Math.floor((lon+180)/6)+1) : zone;
    const phi = lat*rad, lam = (lon-(zone*6-183))*rad;
    const t = Math.sinh(Math.asinh(Math.tan(phi))-e*Math.atanh(e*Math.sin(phi)));
    const xi = Math.atan2(t, Math.cos(lam)), eta = Math.asinh(Math.sin(lam)/Math.hypot(t,Math.cos(lam)));
    let x = eta, y = xi;
    for (let j=1;j<=6;j++) { x += alpha[j]*Math.cos(2*j*xi)*Math.sinh(2*j*eta); y += alpha[j]*Math.sin(2*j*xi)*Math.cosh(2*j*eta); }
    return {zone, hemisphere: lat<0?'S':'N', easting:500000+k*A*x, northing:k*A*y+(lat<0?10000000:0)};
  }
  function utmToLatLon(zone, hemisphere, easting, northing) {
    const x=(easting-500000)/(k*A), y=(northing-(hemisphere==='S'?10000000:0))/(k*A);
    let xi=y, eta=x;
    // Invert the forward Krueger correction by fixed-point iteration.
    for(let i=0;i<12;i++) {
      let dx=0,dy=0;
      for(let j=1;j<=6;j++){dx+=alpha[j]*Math.cos(2*j*xi)*Math.sinh(2*j*eta);dy+=alpha[j]*Math.sin(2*j*xi)*Math.cosh(2*j*eta);}
      xi=y-dy;eta=x-dx;
    }
    const tau=Math.sin(xi)/Math.hypot(Math.sinh(eta),Math.cos(xi));
    let phi=Math.atan(tau);
    for(let i=0;i<12;i++) phi=Math.atan(Math.sinh(Math.asinh(tau)+e*Math.atanh(e*Math.sin(phi))));
    return {lat:phi/rad,lon:(zone*6-183)+Math.atan2(Math.sinh(eta),Math.cos(xi))/rad};
  }
  function toMgrs(lat,lon,digits=5){
    if(!Number.isFinite(lat) || !Number.isFinite(lon) || lon < -180 || lon > 180 || lat < -80 || lat >84) throw new RangeError('Outside the MGRS area');
    if(!Number.isInteger(digits)||digits<1||digits>5) throw new RangeError('Invalid precision');
    const u=latLonToUtm(lat,lon), scale=10**(5-digits);
    return `${u.zone}${bands[Math.min(19,Math.floor((lat+80)/8))]}${columns[u.zone%3][Math.floor(u.easting/100000)-1]}${rows[(Math.floor(u.northing/100000)+(u.zone%2===0?5:0))%20]}${String(Math.floor((u.easting%100000)/scale)).padStart(digits,'0')}${String(Math.floor((u.northing%100000)/scale)).padStart(digits,'0')}`;
  }
  function parse(text){
    const m=/^(\d{1,2})([C-HJ-NP-X])([A-HJ-NP-Z])([A-HJ-NP-V])(\d{0,10})$/.exec(String(text).replace(/\s/g,'').toUpperCase());
    if(!m || +m[1]<1 || +m[1]>60 || m[5].length%2) throw new Error('Invalid MGRS coordinate');
    if(!columns[+m[1]%3].includes(m[3])) throw new Error('Invalid MGRS square');
    return m;
  }
  function squareIntersectsBand(zone, hemisphere, east, north, size, south, top) {
    const west = zone*6-186, right = west+6;
    let polygon = [];
    for (let i=0;i<=32;i++) {
      const t=i/32;
      for (const [lat,lon] of [[south,west+6*t],[south+(top-south)*t,right],[top,right-6*t],[top-(top-south)*t,west]]) {
        const p=latLonToUtm(lat===0&&hemisphere==='S'?-1e-10:lat,lon,zone);
        polygon.push([p.easting,p.northing]);
      }
    }
    // Traverse the four edges in order before clipping the band polygon.
    polygon = [0,1,2,3].flatMap(edge => polygon.filter((_,index)=>index%4===edge));
    for (const [axis,limit,sign] of [[0,east,1],[0,east+size,-1],[1,north,1],[1,north+size,-1]]) {
      const clipped=[];
      for (let i=0;i<polygon.length;i++) {
        const a=polygon[i], b=polygon[(i+1)%polygon.length];
        const ai=(a[axis]-limit)*sign>=0, bi=(b[axis]-limit)*sign>=0;
        if(ai)clipped.push(a);
        if(ai!==bi){const t=(limit-a[axis])/(b[axis]-a[axis]);clipped.push([a[0]+t*(b[0]-a[0]),a[1]+t*(b[1]-a[1])]);}
      }
      polygon=clipped;
      if(!polygon.length)return false;
    }
    return true;
  }
  function fromMgrs(text){
    const m=parse(text), zone=+m[1], band=bands.indexOf(m[2]), south=-80+band*8, north=band===19?84:south+8;
    const d=m[5].length/2, size=10**(5-d), east=(columns[zone%3].indexOf(m[3])+1)*100000+(+m[5].slice(0,d))*size+size/2;
    let row=(rows.indexOf(m[4])-(zone%2===0?5:0)+20)%20;
    for(let ny=row*100000;ny<=10000000;ny+=2000000){
      const p=utmToLatLon(zone,south<0?'S':'N',east,ny+(+m[5].slice(d))*size+size/2);
      // A valid coarse square may straddle a latitude-band or zone edge.
      if(squareIntersectsBand(zone, south<0?'S':'N', east-size/2,
        ny+(+m[5].slice(d))*size, size, south, north)) return p;
    }
    throw new Error('MGRS square is outside its latitude band');
  }
  function formatMgrs(text){const m=parse(text), d=m[5].length/2;return `${m[1]}${m[2]} ${m[3]}${m[4]}${d?' '+m[5].slice(0,d)+' '+m[5].slice(d):''}`;}
  function gridSpacingForZoom(z){return z<5?null:z<8?100000:z<11?10000:1000;}
  function gridLines(bounds,spacing){
    const empty=()=>({type:'FeatureCollection',features:[]}), out=empty();
    if(!spacing || spacing<=0) return out;
    let {west,east,south,north}=bounds; south=Math.max(-80,south);north=Math.min(84,north);
    if(east<west) east+=360;
    if(north<=south || east<=west) return out;
    let count=0;
    for(let world=Math.floor((west+180)/360);world<=Math.floor((east+180)/360);world++) for(let zone=1;zone<=60;zone++){
      const w=Math.max(west,zone*6-186+world*360), ee=Math.min(east,zone*6-180+world*360);
      if(ee<=w) continue;
      for(const [s,nn,hem] of [[Math.max(0,south),north,'N'],[south,Math.min(0,north),'S']]){
        if(nn<=s)continue;
        const samples=[];
        for(let i=0;i<=32;i++)for(const [lat,lon] of [[s,w+(ee-w)*i/32],[nn,w+(ee-w)*i/32],[s+(nn-s)*i/32,w],[s+(nn-s)*i/32,ee]]) samples.push(latLonToUtm(lat===0&&hem==='S'?-1e-10:lat,lon-world*360,zone));
        for(const kind of ['easting','northing']){
          const other=kind==='easting'?'northing':'easting';
          const lo=Math.ceil(Math.min(...samples.map(p=>p[kind]))/spacing)*spacing, hi=Math.max(...samples.map(p=>p[kind]));
          count+=Math.max(0,Math.floor((hi-lo)/spacing)+1);if(count>2000)return empty();
          const omin=Math.min(...samples.map(p=>p[other]))-1000, omax=Math.max(...samples.map(p=>p[other]))+1000;
          for(let value=lo;value<=hi;value+=spacing){
            const point=t=>{const p=utmToLatLon(zone,hem,kind==='easting'?value:t,kind==='northing'?value:t);return [p.lon+world*360,p.lat];};
            const inside=p=>p[0]>=w&&p[0]<=ee&&p[1]>=s&&p[1]<=nn;
            let line=[],prev=point(omin),pt=omin;
            const flush=()=>{if(line.length>1)out.features.push({type:'Feature',properties:{zone,kind,value,label:spacing===100000 ? `${Math.floor(value/1000)} km` : String(((Math.floor(value/1000)%100)+100)%100).padStart(2,'0')},geometry:{type:'LineString',coordinates:line}});line=[];};
            const steps=Math.max(32,Math.ceil((omax-omin)/2000));
            for(let i=1;i<=steps;i++){
              const t=omin+(omax-omin)*i/steps,p=point(t),aIn=inside(prev),bIn=inside(p);
              if(aIn&&!line.length)line.push(prev);
              if(aIn!==bIn){let l=pt,r=t;for(let j=0;j<40;j++){const mid=(l+r)/2;if(inside(point(mid))===aIn)l=mid;else r=mid;}line.push(point((l+r)/2));if(aIn)flush();}
              if(bIn)line.push(p);prev=p;pt=t;
            }flush();
          }
        }
      }
    }return out;
  }
  const api={latLonToUtm,utmToLatLon,toMgrs,fromMgrs,formatMgrs,gridSpacingForZoom,gridLines};
  if(typeof module!=='undefined'&&module.exports)module.exports=api;
  if(root)root.FieldCacheGrid=api;
})(typeof window!=='undefined'?window:null);
