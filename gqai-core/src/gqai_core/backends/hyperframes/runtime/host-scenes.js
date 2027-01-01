/* Frame-only scene renderer. All words, assets, geometry and clocks are inputs. */
(() => {
  const C = {paper:'#F3F2EC', gold:'#E7C890', dim:'#BBC5CA', edge:'#78889C'};
  const clamp = x => Math.max(0, Math.min(1, x));
  const ease = x => (x=clamp(x))*x*(3-2*x);
  const opacity = (item, frame, first) => {
    const start = item.first_frame ?? first;
    if (frame < start) return 0;
    const fade = item.fade_frames ?? (Object.hasOwn(item,'first_frame') && item.type!=='transfer' ? 15 : 0);
    return fade ? ease((frame-start)/fade) : 1;
  };
  function rect(ctx, box, fill, stroke, radius=10) {
    ctx.beginPath();ctx.roundRect(...box, radius);
    if (fill) {ctx.fillStyle=fill;ctx.fill();}
    if (stroke) {ctx.strokeStyle=stroke;ctx.lineWidth=2;ctx.stroke();}
  }
  function lines(ctx, content, width, balanceTail=false) {
    const result=[];let offset=0;
    for (const paragraph of content.split('\n')) {
      let row='',start=offset;const first=result.length;
      for (const character of Array.from(paragraph)) {
        if (row && ctx.measureText(row+character).width>width) {result.push({text:row,start});row='';start=offset;}
        row+=character;offset++;
      }
      result.push({text:row,start});offset++;
      // Caption layout uses the complete text, never the currently visible
      // prefix. Balance only a wrapped paragraph's final one-character row.
      if(balanceTail && result.length-first>1 && Array.from(row).length===1) {
        const prior=result.at(-2),characters=Array.from(prior.text+row);
        let best=null;
        for(let split=2;split<=characters.length-2;split++) {
          const left=characters.slice(0,split).join(''),right=characters.slice(split).join('');
          const a=ctx.measureText(left).width,b=ctx.measureText(right).width;
          if(a<=width && b<=width && (!best || Math.abs(a-b)<best.cost))best={left,right,split,cost:Math.abs(a-b)};
        }
        if(best)result.splice(result.length-2,2,{text:best.left,start:prior.start},{text:best.right,start:prior.start+best.split});
      }
    }
    return result;
  }
  function textLayout(ctx, content, box, size, italic, balanceTail=false) {
    const font=z=>`${italic?'italic ':''}700 ${z}px "GQAIHostSans"`;
    let rows;
    for (;;) {
      ctx.font=font(size);rows=lines(ctx,content,box[2],balanceTail);
      if ((rows.length*size*1.2<=box[3] && rows.every(row=>ctx.measureText(row.text).width<=box[2]+.01)) || size<=1) break;
      size=Math.max(1,size*.94);
    }
    return {size,rows};
  }
  function text(ctx, content, box, size=44, color=C.dim, align='left', italic=false, visibleCount=null, balanceTail=false) {
    if (!content) return;
    ctx.save();ctx.textBaseline='top';ctx.textAlign='left';ctx.fillStyle=color;
    const layout=textLayout(ctx,content,box,size,italic,balanceTail);
    size=layout.size;const rows=layout.rows;
    ctx.shadowColor='#0009';ctx.shadowBlur=3;ctx.shadowOffsetY=3;
    rows.forEach((row,i)=>{
      const fullWidth=ctx.measureText(row.text).width;
      const x=box[0]+(align==='center'?(box[2]-fullWidth)/2:align==='right'?box[2]-fullWidth:0);
      const visible=visibleCount===null?row.text:Array.from(row.text).slice(0,Math.max(0,visibleCount-row.start)).join('');
      if(visible)ctx.fillText(visible,x,box[1]+i*size*1.2);
    });
    ctx.restore();
  }
  const intersects=(a,b)=>a[0]<b[0]+b[2] && a[0]+a[2]>b[0] && a[1]<b[1]+b[3] && a[1]+a[3]>b[1];
  function itemBounds(value) {
    const box=value.rect;
    if(value.type!=='stack')return box;
    let count=value.count,max=count;
    for(const change of value.changes??[]) {count+=change.delta;max=Math.max(max,count);}
    const [dx,dy]=value.step??[0,-13],last=Math.max(0,max-1);
    return [box[0]+Math.min(0,dx*last),box[1]+Math.min(0,dy*last),box[2]+Math.abs(dx*last),box[3]+Math.abs(dy*last)];
  }
  function headerSpace(ctx, content, box, items, gap, size, italic=false) {
    let spaces=[box];
    for(const value of items) {
      if(value.type==='transfer' || (value.type==='stack' && !value.count && !(value.changes??[]).some(change=>change.delta>0)))continue;
      const b=itemBounds(value),obstacle=[b[0]-gap,b[1]-gap,b[2]+gap*2,b[3]+gap*2];
      spaces=spaces.flatMap(a=>{
        if(!intersects(a,obstacle))return [a];
        const [x,y,w,h]=a,[ox,oy,ow,oh]=obstacle,result=[];
        if(oy>y)result.push([x,y,w,Math.min(h,oy-y)]);
        if(oy+oh<y+h)result.push([x,Math.max(y,oy+oh),w,y+h-Math.max(y,oy+oh)]);
        if(ox>x)result.push([x,y,Math.min(w,ox-x),h]);
        if(ox+ow<x+w)result.push([Math.max(x,ox+ow),y,x+w-Math.max(x,ox+ow),h]);
        return result;
      });
      // Keep maximal free rectangles only; overlapping blockers otherwise
      // produce duplicate candidates and unnecessary per-frame work.
      spaces=Array.from(new Map(spaces.map(a=>[a.join(','),a])).values());
      spaces=spaces.filter((a,i)=>!spaces.some((b,j)=>i!==j && a[0]>=b[0] && a[1]>=b[1]
        && a[0]+a[2]<=b[0]+b[2] && a[1]+a[3]<=b[1]+b[3]));
    }
    // A wide, very short strip can have more area than a readable label box.
    // Prefer the actual fitted font size, keeping all explicit item geometry.
    ctx.save();
    const options=spaces.map(box=>({box,size:textLayout(ctx,content,box,size,italic).size}));
    ctx.restore();
    return options.sort((a,b)=>b.size-a.size || b.box[2]*b.box[3]-a.box[2]*a.box[3])[0]?.box;
  }
  function image(ctx, asset, box, fit='contain', circle=false, crop=[0,0,1,1], fill=false, radius=6) {
    if (!asset) throw new Error('Host scene references an unavailable image');
    const [x,y,w,h]=box, [cx,cy,cw,ch]=crop;
    let sx=cx*asset.width,sy=cy*asset.height,sw=cw*asset.width,sh=ch*asset.height;
    const scale=(fit==='cover'?Math.max:Math.min)(w/sw,h/sh),dw=sw*scale,dh=sh*scale;
    ctx.save();ctx.beginPath();
    if (circle) ctx.arc(x+w/2,y+h/2,Math.min(w,h)/2,0,Math.PI*2);
    else ctx.roundRect(x,y,w,h,radius);
    ctx.clip();
    if (fill) {ctx.fillStyle='#101820';ctx.fillRect(x,y,w,h);}
    ctx.drawImage(asset,sx,sy,sw,sh,x+(w-dw)/2,y+(h-dh)/2,dw,dh);ctx.restore();
  }
  function arrow(ctx, points, color=C.gold, dash=false, scale=1) {
    ctx.save();ctx.lineWidth=3*scale;ctx.strokeStyle=color;ctx.fillStyle=color;
    if (dash) ctx.setLineDash([7*scale,9*scale]);
    ctx.beginPath();ctx.moveTo(...points[0]);
    if (points.length===4) ctx.bezierCurveTo(...points[1],...points[2],...points[3]);
    else points.slice(1).forEach(point=>ctx.lineTo(...point));
    ctx.stroke();ctx.setLineDash([]);
    const p=points.at(-1),b=points.at(-2),a=Math.atan2(p[1]-b[1],p[0]-b[0]);
    ctx.beginPath();ctx.moveTo(...p);
    ctx.lineTo(p[0]-14*scale*Math.cos(a-.45),p[1]-14*scale*Math.sin(a-.45));
    ctx.lineTo(p[0]-14*scale*Math.cos(a+.45),p[1]-14*scale*Math.sin(a+.45));
    ctx.closePath();ctx.fill();ctx.restore();
  }
  function item(ctx, value, input, first) {
    const alpha=opacity(value,input.frame,first);
    if (alpha<=0) return;
    ctx.save();ctx.globalAlpha*=alpha;
    const box=value.rect;
    if (value.type==='text') text(ctx,value.text,box,value.size??44,value.color??C.dim,value.align??'left',value.italic??false);
    else if (value.type==='image') image(ctx,input.assets[value.asset],box,value.fit??'contain',value.circle??false,undefined,true);
    else if (value.type==='stack') {
      const count=value.count+(value.changes??[]).filter(change=>input.frame>=change.frame).reduce((n,change)=>n+change.delta,0);
      const step=value.step??[0,-13];
      for(let k=0;k<count;k++) image(ctx,input.assets[value.asset],[box[0]+k*step[0],box[1]+k*step[1],box[2],box[3]]);
    } else if (value.type==='transfer') {
      const p=(input.frame-value.first_frame)/value.duration_frames;
      if (p>=0 && p<1) {
        const u=ease(p),x=box[0]*(1-u)+value.to[0]*u;
        const y=box[1]*(1-u)+value.to[1]*u-(value.arc??55)*Math.sin(Math.PI*u);
        image(ctx,input.assets[value.asset],[x,y,box[2],box[3]]);
      }
    }
    ctx.restore();
  }
  function board(ctx, value, input, first) {
    let pan=0,zoom=1;
    for (const key of value.camera??[]) {
      const p=ease((input.frame-key.first_frame)/key.duration_frames);
      pan+=(key.pan_y??0)*p;zoom+=(key.zoom??0)*p;
    }
    const w=value.width,h=value.height,bs=w/960;
    const [px,py]=value.pivot??[700*bs,1100*bs];
    ctx.save();ctx.translate(px,py-pan);ctx.scale(zoom,zoom);ctx.translate(-px,-py);
    ctx.transform(...(value.transform??[1,0,0,1,0,0]));
    ctx.save();ctx.shadowColor='#000c';ctx.shadowBlur=32*bs;ctx.shadowOffsetX=22*bs;ctx.shadowOffsetY=25*bs;
    rect(ctx,[8*bs,10*bs,w,h],'#08111B',null,10*bs);ctx.restore();
    const bg=ctx.createLinearGradient(0,0,w,h);bg.addColorStop(0,'#222D36');bg.addColorStop(.5,'#19232C');bg.addColorStop(1,'#131D28');
    rect(ctx,[0,0,w,h],bg,'#697A8B',22*bs);rect(ctx,[10*bs,10*bs,w-20*bs,h-20*bs],null,'#33424F',16*bs);
    for (let y=30*bs;y<h;y+=37*bs) {ctx.strokeStyle='#B7C0CC05';ctx.lineWidth=bs;ctx.beginPath();ctx.moveTo(18*bs,y);ctx.lineTo(w-20*bs,y-12*bs);ctx.stroke();}
    for (const x of [25*bs,w-25*bs]) for (const y of [25*bs,h-25*bs]) {
      const dx=x===25*bs?1:-1,dy=y===25*bs?1:-1;
      ctx.strokeStyle='#829299';ctx.lineWidth=bs;ctx.beginPath();ctx.moveTo(x+dx*40*bs,y+dy*9*bs);
      ctx.lineTo(x+dx*40*bs,y);ctx.lineTo(x,y);ctx.lineTo(x,y+dy*40*bs);ctx.lineTo(x+dx*9*bs,y+dy*40*bs);ctx.stroke();
    }
    text(ctx,value.title??'',[60*bs,100*bs,w-120*bs,80*bs],67*bs,C.paper,'center',true);
    text(ctx,value.subtitle??'',[60*bs,186*bs,w-120*bs,40*bs],22*bs,'#96A3AA','center');
    ctx.strokeStyle='#61717D';ctx.lineWidth=bs;ctx.beginPath();ctx.moveTo(w*.115,229*bs);ctx.lineTo(w*.885,229*bs);ctx.stroke();
    const numbers=new Map(value.nodes.filter(node=>(node.title??'').trim() || (node.items??[]).length).map((node,i)=>[node.id,i+1]));
    value.nodes.forEach(node=>{
      const alpha=opacity(node,input.frame,first);if(alpha<=0)return;
      const [x,y,nw,nh]=node.rect,nx=nw/840,ny=nh/350,ns=Math.min(nx,ny);
      ctx.save();ctx.globalAlpha*=alpha;ctx.translate(x,y);
      const fill=ctx.createLinearGradient(0,0,nw,nh);fill.addColorStop(0,'#354154');fill.addColorStop(.5,'#293446');fill.addColorStop(1,'#243041');
      rect(ctx,[0,0,nw,nh],fill,C.edge,10*ns);
      ctx.save();ctx.setLineDash([6*ns,8*ns]);ctx.strokeStyle='#8593A1';ctx.lineWidth=ns;ctx.strokeRect(11*nx,11*ny,nw-22*nx,nh-22*ny);ctx.restore();
      const parts=node.items??[],title=node.title??'';
      const titleBox=[155*nx,38*ny,Math.max(1,nw-180*nx),80*ny];
      // A caller-authored title in the header replaces the automatic header,
      // including its ordinal. Identical body text remains an ordinary item.
      const explicit=title.trim() && parts.some(part=>part.type==='text' && part.text.trim()===title.trim()
        && part.rect[1]<80*ny && intersects(part.rect,[0,0,nw,118*ny]));
      if(!explicit) {
        const number=String(numbers.get(node.id)),numberSize=Math.min(176*ns,nh*.5);
        const numberBox=headerSpace(ctx,number,[28*nx,24*ny,110*nx,190*ny],parts,12*ns,numberSize);
        const available=headerSpace(ctx,title,titleBox,parts,12*ns,62*ns,true);
        if(numbers.has(node.id) && numberBox)text(ctx,number,numberBox,numberSize,'#657690');
        if(available)text(ctx,title,available,62*ns,C.paper,'left',true);
      }
      for(const part of parts) item(ctx,part,input,first);
      ctx.restore();
    });
    const lookup=new Map(value.nodes.map(node=>[node.id,node]));
    for(const rel of value.relations??[]) {
      const from=lookup.get(rel.from),to=lookup.get(rel.to);
      const alpha=Math.min(opacity(rel,input.frame,first),opacity(from,input.frame,first),opacity(to,input.frame,first));
      if(alpha<=0)continue;
      const a=from.rect,b=to.rect,ax=a[0]+a[2],ay=a[1]+a[3]/2,bx=b[0]+b[2],by=b[1]+b[3]/2;
      const edge=Math.max(ax,bx)+35*bs;
      ctx.save();ctx.globalAlpha*=alpha;
      arrow(ctx,[[ax,ay],[edge,ay],[edge,by],[bx+8*bs,by]],rel.kind==='condition'?C.gold:'#91A3AC',rel.kind==='parallel',bs);ctx.restore();
    }
    ctx.restore();
  }
  window.GQAIHostScenes = {
    draw(ctx,input) {
      const d=input.data,frame=input.frame,w=d.width,h=d.height;
      const scene=d.scenes.find(value=>frame>=value.first_frame&&frame<value.end_frame);
      if(!scene)throw new Error('Project frame is outside host-scenes coverage');
      ctx.save();ctx.scale(input.width/w,input.height/h);
      ctx.fillStyle=d.background??'#0B1118';ctx.fillRect(0,0,w,h);
      if(scene.type==='board') {
        const bg=ctx.createRadialGradient(w*.32,h*.23,10,w*.46,h*.47,h*.84);
        bg.addColorStop(0,'#26303A');bg.addColorStop(1,d.background??'#090E15');ctx.fillStyle=bg;ctx.fillRect(0,0,w,h);
        board(ctx,scene.board,input,scene.first_frame);
      } else if(scene.type==='footage') image(ctx,input.assets[scene.asset],[0,0,w,h],scene.fit??'cover',false,undefined,false,0);
      else image(ctx,input.source,[0,0,w,h],'cover',false,undefined,false,0);
      const presenter=scene.presenter??(scene.type==='presenter'?false:d.presenter);
      if(presenter) {
        image(ctx,input.source,presenter.rect,presenter.fit??'cover',presenter.circle??false,presenter.crop??[0,0,1,1]);
        ctx.save();ctx.strokeStyle='#AFBDBD';ctx.lineWidth=2;
        if(presenter.circle) {const [x,y,pw,ph]=presenter.rect;ctx.beginPath();ctx.arc(x+pw/2,y+ph/2,Math.min(pw,ph)/2,0,Math.PI*2);ctx.stroke();}
        else rect(ctx,presenter.rect,null,'#AFBDBD',8);
        ctx.restore();
      }
      const cap=(d.captions??[]).find(value=>frame>=value.first_frame&&frame<value.end_frame);
      if(cap) {
        const style=d.caption_style??{},box=style.rect??[w*.075,h*.885,w*.85,h*.1];
        const visibleCount=cap.reveals?cap.reveals.reduce((count,reveal)=>frame>=reveal.first_frame?reveal.end_char:count,0):null;
        text(ctx,cap.text,box,style.size??62*w/1080,style.color??C.paper,'center',false,visibleCount,true);
      }
      if(d.label) text(ctx,d.label,[30*w/1080,35*w/1080,w-60*w/1080,45*w/1080],22*w/1080,'#9AACB7','right');
      ctx.restore();
    }
  };
})();
