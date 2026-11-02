/* Unions: C layout, by value, inside a struct, an anonymous member, a
   union of a struct, and a packed union whose layout needs no packing. */
union num {
    long i;
    double d;
    unsigned char bytes[8];
};

struct tagged {
    int kind;
    union num value;
    union {
        short s;
        char c;
    } small;
};

union num twice(union num n);

union __attribute__((packed)) flat {
    unsigned char a;
    unsigned char b[3];
};
