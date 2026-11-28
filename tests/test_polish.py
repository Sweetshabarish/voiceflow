import unittest

from voiceflow.polish import polish, polish_live, parse_pairs, apply_pairs


class PolishTests(unittest.TestCase):
    def test_fillers_and_stutters_are_removed_and_sentence_is_capitalized(self):
        self.assertEqual(polish("um so I I think, uh, we should ship it tomorrow."),
                         "So I think, we should ship it tomorrow.")
        self.assertEqual(polish("Uh, hello there."), "Hello there.")
        self.assertEqual(polish("we can go go go now"), "We can go now")

    def test_legitimate_words_are_not_treated_as_fillers(self):
        text = "The umbrella had had a hummingbird on it, I'm sure."
        self.assertEqual(polish(text), text)
        self.assertEqual(polish("Period of time and the colon cancer comma splice"),
                         "Period of time and the colon cancer, splice")

    def test_spoken_commands(self):
        self.assertEqual(polish("Hi Amlan, new line. please find the report attached. New paragraph. thanks"),
                         "Hi Amlan\nPlease find the report attached\n\nThanks")
        self.assertEqual(polish("is this ready question mark yes full stop"), "Is this ready? Yes.")
        self.assertEqual(polish("items new line bullet point apples new line bullet point rice"),
                         "Items\n• Apples\n• Rice")

    def test_scratch_that_removes_the_previous_sentence(self):
        self.assertEqual(polish("Send it on Monday. Send it on Tuesday. Scratch that. Send it on Friday."),
                         "Send it on Monday. Send it on Friday.")
        self.assertEqual(polish("hello scratch that"), "")

    def test_commands_and_formatting_can_be_switched_off(self):
        raw = "um add a new line here"
        self.assertEqual(polish(raw, {"smart_format": False, "voice_commands": False}), raw)
        self.assertEqual(polish(raw, {"smart_format": True, "voice_commands": False}), "Add a new line here")

    def test_dictionary_and_snippets(self):
        settings = {"replacements": "ener core => EnerCore\nmod bus = Modbus\n# comment\nbroken line",
                    "snippets": "my work mail => shabarish@example.com\nsign off => Regards,\\nShabarish"}
        self.assertEqual(polish("the Ener-Core gateway reads mod bus registers", settings),
                         "The EnerCore gateway reads Modbus registers")
        self.assertEqual(polish("write to my work mail. Sign off.", settings),
                         "Write to shabarish@example.com. Regards,\nShabarish.")

    def test_indic_text_is_preserved(self):
        for text in ("नमस्ते, आप कैसे हैं?", "வணக்கம், நீங்கள் எப்படி இருக்கிறீர்கள்?", "నమస్కారం, మీరు ఎలా ఉన్నారు?"):
            self.assertEqual(polish(text), text)
        self.assertEqual(polish("मीटिंग कल है new line धन्यवाद"), "मीटिंग कल है\nधन्यवाद")
        self.assertEqual(polish("எனர் கோர் நல்லது", {"replacements": "எனர் கோர் => EnerCore"}), "EnerCore நல்லது")

    def test_numbers_urls_and_decimals_are_untouched(self):
        text = "Set it to 3.5 kW at 10:30, see energeia.in/docs?id=2."
        self.assertEqual(polish(text), text)

    def test_parse_pairs_orders_longer_phrases_first_and_caps_count(self):
        pairs = parse_pairs("a b => X\na b c => Y")
        self.assertEqual(pairs[0], ("a b c", "Y"))
        self.assertEqual(apply_pairs("say a b c now", pairs), "say Y now")
        self.assertEqual(len(parse_pairs("\n".join(f"w{i} => v{i}" for i in range(1000)))), 300)
        self.assertEqual(parse_pairs(None), [])

    def test_live_polish_is_stable_and_leaves_commands_for_the_closing_pass(self):
        settings = {"replacements": "voice flow => VoiceFlow", "snippets": "sign off => Bye"}
        spoken = "um hello this is voice flow new line sign off,"
        steps = [polish_live(" ".join(spoken.split()[:count]), settings) for count in range(1, 11)]
        self.assertEqual(steps[1], "Hello")
        self.assertEqual(steps[-1], "Hello this is VoiceFlow new line sign off,")
        self.assertTrue(all("\n" not in step for step in steps))
        self.assertEqual(polish(spoken, settings), "Hello this is VoiceFlow\nBye.")

    def test_empty_and_whitespace(self):
        self.assertEqual(polish(""), "")
        self.assertEqual(polish("   \n "), "")
        self.assertEqual(polish("um."), "")


if __name__ == "__main__":
    unittest.main()
