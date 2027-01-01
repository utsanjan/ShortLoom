import pytest

from autopilot.voice.kokoro_tts import speakable
from autopilot.voice.numbers import cardinal, say_numbers


@pytest.mark.parametrize(
    ("written", "said"),
    [
        ("He stole ₹20,00,000.", "He stole twenty lakh rupees."),
        ("It was 2000000 rupees.", "It was twenty lakh rupees."),  # read as two thousand before
        ("A ₹4.5 crore fraud", "A four point five crore rupees fraud"),
        ("₹50L stolen, then ₹1", "fifty lakh rupees stolen, then one rupee"),
        ("Rs. 500 a day", "five hundred rupees a day"),
        ("He lost 1,50,000 rupees", "He lost one lakh fifty thousand rupees"),
        (
            "They lost $2.3 billion and $1",
            "They lost two point three billion dollars and one dollar",
        ),
        ("2000000 users", "two million users"),
        (
            "In 1994, 2007 and 2019",
            "In nineteen ninety-four, two thousand seven and twenty nineteen",
        ),
        ("2000 people, 5k views", "two thousand people, five thousand views"),
        ("the 21st call, 50% off", "the twenty-first call, fifty percent off"),
        ("From 2019-2021", "From twenty nineteen to twenty twenty-one"),
        ("COVID-19 and iOS 17", "COVID-nineteen and iOS seventeen"),
    ],
)
def test_money_and_numbers_are_read_as_a_narrator_says_them(written, said):
    assert say_numbers(speakable(written)) == said


def test_big_numbers():
    assert (
        cardinal(1_234_567)
        == "one million two hundred thirty-four thousand five hundred sixty-seven"
    )
    assert (
        cardinal(12_345_678, indian=True)
        == "one crore twenty-three lakh forty-five thousand six hundred seventy-eight"
    )
