int main(int argc, char **argv)
{
    int* p = new int(42);
    int* q = p;
    if (argc > 1)
        delete p;
    return *q;
}
