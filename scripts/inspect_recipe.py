"""Inspect a recipe through the retained schema; does not execute processing."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'app'))
from schema import normalize_recipe, recipe_hash

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('recipe', type=Path)
args = parser.parse_args()
recipe = normalize_recipe(json.loads(args.recipe.read_text()))
print(json.dumps({'recipe': recipe, 'scientific_intent_sha256': recipe_hash(recipe)}, indent=2, allow_nan=False))
