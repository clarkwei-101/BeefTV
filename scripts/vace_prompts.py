"""
Build one Wan2.1 VACE prompt per shot for the clarkweiTV character swap.

The prompt describes the CHARACTER that should occupy the masked region plus
the scene's look, so the VACE inpaint regenerates the masked area as the new
character while the unmasked area stays untouched.

Scene and character identity follow
`人物替换_Seedance2.0提示词_红发女与红肥鸟.md`; the per-shot beat list below
was derived from the actual cuts of the source video (26 shots).

Writes /tmp/vace_prompts.json: {shot_id: prompt}
"""
import json

CHAR_GIRL = ("a young anime woman with vivid crimson-red shoulder-length hair, "
             "big bright blue eyes with dark eyeliner, fair skin, wearing a "
             "futuristic navy-blue and black tech bodysuit with red trim, red "
             "fringe skirt panels, black gloves with red accents and a red belt")

CHAR_BIRD = ("a chubby round cartoon red bird creature with a plump red body, "
             "fluffy red crest feathers on its head, small dark eyes and a wide "
             "open beak, wearing a simple red shirt and red pants")

STYLE = ("anime cel-shaded style, dramatic red key light from the side against a "
         "dark interior, deep crimson and black palette, cinematic contrast, "
         "sharp rim light on the subject, 35mm film look, high detail")

NEGATIVE = ("bright washed out colors, low quality, blurry, deformed face, "
            "distorted anatomy, extra limbs, extra fingers, watermark, text, "
            "logo, subtitles, 3d render, photorealistic skin, oversaturated "
            "highlights, duplicate character, deformed bird beak")

# shot id -> (who is in frame, beat)
SHOTS = {
    0:  ("girl", "the red-haired woman steps into frame from the right, glancing back over her shoulder"),
    1:  ("girl", "close-up, the red-haired woman turns her head and speaks, hair swaying"),
    2:  ("girl", "the red-haired woman looks down and reaches for something out of frame"),
    3:  ("both", "the red-haired woman stands over the chubby red bird and reaches down to pat its head"),
    4:  ("both", "the red bird hops up and down excitedly while the woman watches"),
    5:  ("girl", "close-up, the red-haired woman smiles faintly"),
    6:  ("bird", "the chubby red bird blinks and tilts its head"),
    7:  ("both", "the red bird clings to the woman's leg as she walks"),
    8:  ("girl", "the red-haired woman glances back over her shoulder"),
    9:  ("both", "the woman kneels and holds the red bird up at eye level"),
    10: ("bird", "close-up of the chubby red bird wobbling its head"),
    11: ("both", "the red bird presses against the woman's chest, she cradles it"),
    12: ("girl", "the red-haired woman looks down, hair falling forward"),
    13: ("both", "the woman sets the red bird down, it looks up at her"),
    14: ("both", "wide shot, the woman walks with the red bird trotting beside her"),
    15: ("bird", "the chubby red bird waddles forward"),
    16: ("both", "the woman reaches down, the red bird dodges playfully"),
    17: ("girl", "close-up, the red-haired woman laughs softly"),
    18: ("both", "the red bird jumps up, the woman catches it"),
    19: ("both", "the woman and the red bird move through the red-lit room"),
    20: ("bird", "extreme close-up of the red bird's face"),
    21: ("girl", "the red-haired woman turns away, red hair swinging"),
    22: ("both", "the woman lifts the red bird up high, it spreads its wings"),
    23: ("both", "the red bird settles down in the woman's arms"),
    24: ("girl", "close-up, the red-haired woman's eyes catch the red light"),
    25: ("both", "final shot, the woman walks out of frame with the red bird following"),
}


def build_prompt(who, beat):
    if who == "girl":
        subj = CHAR_GIRL
    elif who == "bird":
        subj = CHAR_BIRD
    else:
        subj = CHAR_GIRL + " together with " + CHAR_BIRD
    return (f"{subj}. {beat}. {STYLE}")


def main():
    out = {}
    for sid, (who, beat) in SHOTS.items():
        out[str(sid)] = build_prompt(who, beat)
    with open("/tmp/vace_prompts.json", "w") as fh:
        json.dump(out, fh, indent=1, ensure_ascii=False)
    print(f"wrote {len(out)} prompts")
    for k in list(out)[:3]:
        print(k, out[k][:160])


if __name__ == "__main__":
    main()
