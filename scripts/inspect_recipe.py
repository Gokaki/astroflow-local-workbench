"""Review and edit a local image-processing recipe."""
import argparse
from copy import deepcopy
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'app'))
from schema import FIELDS, RecipeError, get_path, normalize_recipe, recipe_hash, set_path


def strict_json(text):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError('Duplicate JSON key: '+key)
            result[key] = value
        return result
    def constant(value):
        raise ValueError('Nonfinite JSON number is not supported: '+value)
    return json.loads(text, object_pairs_hook=pairs, parse_constant=constant)


def edit_recipe(recipe, assignments):
    """Apply named descriptor values and validate the whole edited recipe."""
    edited = deepcopy(recipe)
    paths = {field['path'] for field in FIELDS}
    seen = set()
    for assignment in assignments:
        if '=' not in assignment:
            raise ValueError('Use --set PATH=JSON_VALUE, for example resources.threads=2')
        path, raw = assignment.split('=', 1)
        if path not in paths:
            raise ValueError('Unknown editable parameter '+repr(path)+'; use --fields to list supported paths')
        if path in seen:
            raise ValueError('Parameter assigned more than once: '+path)
        seen.add(path)
        try:
            value = strict_json(raw)
        except ValueError as exc:
            raise ValueError(path+': value must be JSON (quote string values): '+str(exc)) from exc
        set_path(edited, path, value)
    edited = normalize_recipe(edited)
    changes = [{'path': path, 'before': get_path(recipe, path), 'after': get_path(edited, path)}
               for path in sorted(seen) if get_path(recipe, path) != get_path(edited, path)]
    if changes:
        edited['revision'] = recipe['revision']+1
    return edited, changes


def summary(recipe):
    selected = sum(len(row.get('frame_ids', [])) for row in recipe['inputs'])
    warnings = []
    if not selected:
        warnings.append('Select science images before starting a processing job.')
    unknown = [row['channel'] for row in recipe['inputs']
               if row.get('declared_state', {}).get('signal_linearity') == 'unknown']
    if unknown:
        warnings.append('Signal linearity is unknown for: '+', '.join(unknown)+'. Check the actual image history before linear processing.')
    if recipe['registration']['method'] == 'astrometric_sip' and not recipe['registration'].get('local_registration_sequence'):
        warnings.append('SIP remapping needs an existing matching local registration sequence and calibrated SIP WCS images.')
    cpus = os.cpu_count()
    threads = recipe['resources'].get('threads')
    if cpus and threads and threads > cpus:
        warnings.append('The configured thread ceiling exceeds the '+str(cpus)+' logical CPUs reported by this Python runtime.')
    return {'workflow': recipe['workflow'], 'composition': recipe['composition']['mode'],
            'selected_science_frames': selected, 'input_channels': [row['channel'] for row in recipe['inputs']],
            'resources': dict(recipe['resources'], host_logical_cpus=cpus),
            'resource_scope': 'Configured ceilings only; actual memory depends on image dimensions, stages and installed native tools.',
            'warnings': warnings, 'processing_started': False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False,
        epilog="String example: --set 'registration.interpolation=\"linear\"'. Saving always requires a new output path.")
    parser.add_argument('recipe', type=Path, help='Existing local recipe JSON; remains unchanged')
    parser.add_argument('--fields', nargs='?', const='', default=None, metavar='PREFIX', help='Show editable paths, values and bounds; optionally filter, for example --fields resources')
    parser.add_argument('--set', dest='assignments', action='append', default=[], metavar='PATH=JSON_VALUE', help='Edit a parameter; repeat for other paths')
    parser.add_argument('--summary', action='store_true', help='Print a compact review with changes and input/resource warnings')
    parser.add_argument('--plan', action='store_true', help='Include the planned processing stages and their settings')
    parser.add_argument('--output', type=Path, help='Save validated recipe JSON to a new path; never overwrite')
    args = parser.parse_args(argv)
    try:
        if args.recipe.stat().st_size > 2*1024*1024:
            raise ValueError('Recipe JSON exceeds the 2 MiB inspection limit')
        original = normalize_recipe(strict_json(args.recipe.read_text(encoding='utf-8')))
        recipe, changes = edit_recipe(original, args.assignments)
        result = {'scientific_intent_sha256': recipe_hash(recipe), 'changes': changes,
                  'summary': summary(recipe)}
        if not args.summary:
            result['recipe'] = recipe
        if args.fields is not None:
            fields = [field for field in FIELDS if not args.fields or field['path'] == args.fields or field['path'].startswith(args.fields+'.')]
            if not fields:
                raise ValueError('No editable fields match '+repr(args.fields)+'. Use --fields to list all paths.')
            result['fields'] = [dict(field, current=get_path(recipe, field['path'])) for field in fields]
        if args.plan:
            from plan import build_plan
            nodes, plan_hash = build_plan(recipe)
            result['plan'] = {'nodes': nodes, 'sha256': plan_hash}
        if args.output:
            payload = json.dumps(recipe, indent=2, allow_nan=False)+'\n'
            # Do not create output folders until the whole edited recipe is valid.
            args.output.parent.mkdir(parents=True, exist_ok=True)
            with args.output.open('x', encoding='utf-8') as stream:
                stream.write(payload)
            result['saved_recipe'] = str(args.output.resolve())
        print(json.dumps(result, indent=2, allow_nan=False))
        return 0
    except RecipeError as exc:
        parser.exit(2, 'Recipe needs correction:\n'+''.join('  '+row['field']+': '+row['message']+'\n' for row in exc.errors))
    except (OSError, ValueError, TypeError, KeyError) as exc:
        parser.exit(2, 'Recipe error: '+str(exc)+'\n')


if __name__ == '__main__':
    raise SystemExit(main())
