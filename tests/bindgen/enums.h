/* C enums: an integer alias of the underlying type plus one constant per
   enumerator, never a Charmi `enum`; named, typedef'd anonymous, anonymous
   without a typedef, unsigned, negative and explicit-width ones. */
enum color { RED, GREEN = 5, BLUE };

typedef enum { MODE_A = -2, MODE_B = 0, MODE_C = 3 } mode;

enum { LONELY = 42 };

enum big { BIG_MAX = 0xffffffffu };

enum wide { WIDE_NEG = -1, WIDE_LARGE = 0x7fffffffffLL };

enum color paint(enum color c, mode m);

struct pixel {
    enum color c;
    enum { DIM, BRIGHT } level;
};
