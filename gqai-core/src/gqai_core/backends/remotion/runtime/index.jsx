import React from 'react';
import {AbsoluteFill, Composition, getInputProps, interpolate, registerRoot, spring, useCurrentFrame, useVideoConfig} from 'remotion';

function Animation({preset, text, font_size, color, position_norm, strength}) {
  const frame = useCurrentFrame();
  const {fps, durationInFrames} = useVideoConfig();
  const enter = spring({frame, fps, config: {damping: 14, stiffness: 170, mass: .7}});
  const exit = interpolate(frame, [Math.max(0, durationInFrames-12), durationInFrames-1], [1, 0], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'});
  const [x, y] = position_norm;
  const position = {position: 'absolute', left: `${x*100}%`, top: `${y*100}%`};
  if (preset === 'pulse-ring') {
    const size = font_size*3;
    const scale = .65+enter*.35+Math.sin(frame/fps*5)*.06*strength;
    return <AbsoluteFill><svg width={size} height={size} viewBox="0 0 200 200"
      style={{...position, transform: `translate(-50%,-50%) scale(${scale})`, opacity: enter*exit}}>
      <circle cx="100" cy="100" r="78" fill="none" stroke={color} strokeWidth="8"
        strokeDasharray="390 100" transform={`rotate(${frame*2} 100 100)`}/>
      <circle cx="100" cy="100" r="58" fill="none" stroke={color} strokeWidth="2" opacity=".5"/>
      <text x="100" y="108" fill={color} textAnchor="middle" fontSize="25" fontFamily="Microsoft YaHei,sans-serif">{text}</text>
    </svg></AbsoluteFill>;
  }
  const scale = preset === 'text-pop' ? .2+enter*.8 : preset === 'rotate-in' ? .4+enter*.6 : 1;
  const translateY = preset === 'slide-up' ? (1-enter)*100*strength : 0;
  const rotation = preset === 'rotate-in' ? (1-enter)*-75*strength : 0;
  return <AbsoluteFill><div style={{...position,
    transform: `translate(-50%,-50%) translateY(${translateY}px) rotate(${rotation}deg) scale(${scale})`,
    opacity: enter*exit, color, fontSize: font_size, fontFamily: 'Microsoft YaHei,sans-serif',
    fontWeight: 900, maxWidth: '86%', textAlign: 'center', whiteSpace: 'pre-wrap', lineHeight: 1.2,
    textShadow: '0 3px 10px rgba(0,0,0,.65)'}}>{text}</div></AbsoluteFill>;
}

function Root() {
  const props = getInputProps();
  return <Composition id="GQAIAnimation" component={Animation} width={props.width}
    height={props.height} fps={props.fps} durationInFrames={props.durationInFrames}
    defaultProps={props}/>;
}
registerRoot(Root);
