#include <vector>

int main()
{
    std::vector<int> values{42};
    int* borrowed = &values.front();
    values.reserve(values.capacity() + 1);
    return *borrowed;
}
