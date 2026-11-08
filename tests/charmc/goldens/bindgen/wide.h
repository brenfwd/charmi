/* Constructs wider than 100 columns: charmc bindgen lays them out as
   charmi0 fmt did (decisions D-1434). */
struct a_rather_long_struct_name_for_layout_checks {
    int a_rather_long_field_name_to_push_the_line_out;
    int (*callback)(void *context, int code, long value, const char *message, void *extra, double more_stuff);
    void (*nested)(int (*inner)(void *a, void *b, void *c, void *d, void *e, void *f, void *g), int tail, ...);
    long another_quite_long_field_name_for_the_array[4];
};
typedef int (*a_long_callback_type_name_t)(const char *first, const char *second, unsigned long third, int f);
int long_signature(int first_parameter, int second_parameter, int third_parameter, int fourth);
int variadic_long_signature(const char *format_string_parameter, unsigned long another_one, ...);
#define A_VERY_LONG_MACRO_NAME_THAT_KEEPS_GOING_AND_GOING_UNTIL_IT_DOES_NOT_FIT 1234567890
#define A_VERY_LONG_NEGATIVE_MACRO_NAME_THAT_KEEPS_GOING_AND_GOING_UNTIL_IT_NOT_FIT (-1234567890)
#define A_VERY_LONG_FLOAT_MACRO_NAME_THAT_KEEPS_GOING_AND_GOING_UNTIL_IT_DOES_NOT_FIT 1.5e300
#define A_LONG_STRING_MACRO "a string that is long enough to push the constant past the hundredth column"
enum a_long_enum_name_for_the_layout_test { A_LONG_ENUMERATOR_NAME_FOR_THE_LAYOUT_TEST_THAT_GOES_ON = 7 };
