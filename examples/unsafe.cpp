int main()
{
    int* p = new int(42);
    int* q = p;
    delete p;
    return *q; // Use after free through the retained alias.
}
