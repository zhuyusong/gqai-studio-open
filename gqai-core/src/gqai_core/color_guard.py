"""Local missing-color check; passing is not proof of visual equivalence."""
from .visual_qa import _frames, WIDTH, HEIGHT


def counts(image):
    red = yellow = 0
    for r,g,b in image.convert('RGB').getdata():
        red += r > 150 and g < r*.55 and b < r*.65
        yellow += r > 140 and g > 110 and b < min(r,g)*.55
    return {'red':red,'yellow':yellow}


def compare(reference, rendered, table):
    fps = table['project']['fps']
    effects = [effect for effect in table['effects'] if effect['effect_id']=='REFERENCE_TEXT@1']
    indices = {n for effect in effects for n in range(*effect['range'])}
    left, right = _frames(reference,indices,fps=fps), _frames(rendered,indices,fps=fps)
    failures = []
    for index,effect in enumerate(effects):
        b = effect['params']['bbox_norm']
        box = (int(b[0]*WIDTH),int(b[1]*HEIGHT),int(b[2]*WIDTH),int(b[3]*HEIGHT))
        for frame in range(*effect['range']):
            original = counts(left[frame].crop(box))
            result = counts(right[frame].crop(box))
            for color in ('red','yellow'):
                threshold = max(20,(box[2]-box[0])*(box[3]-box[1])*.005)
                if original[color] >= threshold and result[color] < original[color]*.12:
                    failures.append({'effect_index':index,'frame':frame,'color':color,
                                     'reference_pixels':original[color],'rendered_pixels':result[color]})
    return {'passed':not failures,'checked_layer_frames':sum(e['range'][1]-e['range'][0] for e in effects),
            'failures':failures,'limitations':'只检测明显红黄颜色缺失；背景颜色可能触发误报，通过不代表位置、文字或动画合格。'}
